"""The bridge the window calls (window.pywebview.api.*). Every public method is reachable from the page;
everything else starts with "_" so pywebview does not expose it.

Values from the page are checked here: they cross from the window into a process that runs as admin.
"""
import os
import tempfile
import threading

from . import disks, settings
from .copier import FileSource, RescueError
from .job import Job, load_state, open_disk, rescue_folder

DEMO_NUMBER = 99          # the demo disk's number in the step 1 list


class Api:
    def __init__(self, *, demo=False, job=None, ps=disks.run_ps, window=None, tour_place=None):
        self._job = job or Job()
        self._demo, self._ps, self._window = demo, ps, window
        self._tour_place = tour_place     # --tour: the save folder, picked with no dialog, demo disk read slowly
        self._disks, self._number, self._place = [], None, None
        self._selftest = None
        if not demo:
            self._job.refind = self._refind

    # --- step 1 --------------------------------------------------------------------------------
    def status(self):
        return self._job.status()

    def list_disks(self):
        if self._demo:
            from .demo.disk import INFO
            self._disks = [{"number": DEMO_NUMBER, **INFO}]
        else:
            self._disks = disks.list_disks(self._ps)
        return [{k: d[k] for k in ("number", "name", "size", "bus")} for d in self._disks]

    def pick_disk(self, number):
        d = next((d for d in self._disks if d["number"] == number), None)
        if d is None:
            raise RescueError("no_disk", "That disk is not in the list any more. Click Look again.")
        if self._demo:
            from .demo.disk import IDENT, demo_disk
            fake = demo_disk(os.path.join(settings.data_dir(), "demo-disk"))
            if self._tour_place:
                from .tour import SlowSource
                src = SlowSource(fake.path, fake.size, bad=fake.bad)
            else:
                src = FileSource(fake.path, fake.size, bad=fake.bad)
            ident = IDENT
        else:
            src, ident = open_disk(d["path"])
        self._number = None if self._demo else number
        self._job.set_disk(src, ident, {k: d[k] for k in ("name", "size", "bus")})

    def _refind(self):
        """R21: Windows may give a replugged disk a new number. Finds it by size, serial and model."""
        want = self._job.ident
        for d in disks.list_disks(self._ps):
            if d["size"] != want["size"]:
                continue
            try:
                if disks.same_disk(want, disks.identity(d["path"])):
                    return d["path"]
            except OSError:
                pass
        return None

    # --- step 2 --------------------------------------------------------------------------------
    def pick_folder(self):
        if self._tour_place:
            return self._tour_place
        import webview
        got = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        return got[0] if got else None

    def check_place(self, path):
        """{ok, free, needs, same_disk, message}. same_disk = this folder holds a rescue of this disk (R13)."""
        job = self._job
        if job.src is None:
            raise RescueError("no_disk", "Pick the broken disk first.")
        out = {"ok": False, "free": 0, "needs": job.src.size, "same_disk": False, "message": None}
        if not isinstance(path, str) or not os.path.isdir(path) or not _writable(path):
            out["message"] = "msg_not_writable"
            return out
        r = disks.check_place(path, self._number, 0, job.src.size, ps=self._ps)
        out["free"] = r["free"]
        out["needs"] = disks.space_needed([(0, job.src.size)], r["fs"], job.piece)
        if r["code"] == "same_disk":
            out["message"] = "msg_on_broken_disk"
            return out
        state = os.path.join(rescue_folder(path, job.ident), "rescue.json")
        if os.path.exists(state):
            try:
                if not disks.same_disk(load_state(state)["disk"], job.ident):
                    raise RescueError("other_disk", "This folder holds the rescue of a different disk. "
                                                    "Pick another folder. Nothing was changed.")
            except RescueError as e:
                out["message"] = e.text
                return out
            out["same_disk"] = True
        out["ok"] = True
        self._place = path
        return out

    def _open_place(self):
        """Opens the rescue folder once, at the first start. True when it continues an earlier rescue."""
        if self._job.store is not None:
            return False
        if self._place is None:
            raise RescueError("no_place", "Pick a safe place first.")
        return self._job.set_place(self._place)

    # --- steps 3 to 5 --------------------------------------------------------------------------
    def start_scan(self):
        self._open_place()
        self._job.start_scan()

    def set_ticks(self, paths):
        if not isinstance(paths, list):
            raise RescueError("ticks", "The ticked folders were not understood.")
        self._job.set_ticks(paths)

    def start_rescue(self):
        if self._open_place() and not self._job.action:
            return self._job.start_scan()     # the earlier rescue stopped before its quick scan
        self._job.start_rescue()

    def pause(self):
        """R23. When closing the window asked for it, the window closes once the map is saved."""
        job = self._job
        closing, job.ask_pause = job.ask_pause, False
        job.pause()
        if closing and self._window:
            threading.Thread(target=lambda: (job.join(60), self._window.destroy()), daemon=True).start()

    def resume(self):
        self._job.resume()

    def rescue_rest(self):
        self._job.rescue_rest()

    def find_photos(self):
        self._job.find_photos()

    def open_files(self):
        folder = self._rescue_dir()
        files = os.path.join(folder, "Files")
        os.makedirs(files, exist_ok=True)
        os.startfile(files)

    def save_list(self):
        path = os.path.join(self._rescue_dir(), "rescue-list.csv")
        if not os.path.exists(path):
            raise RescueError("no_list", "The list is made when a rescue finishes.")
        os.startfile(os.path.dirname(path))
        return path

    def make_image(self):
        """R29: one .img for expert tools, on the job's own thread so nothing else touches the copy."""
        job = self._job
        self._rescue_dir()
        if job.thread and job.thread.is_alive():
            raise RescueError("busy", "Still working. Pause first, or wait for it to finish.")
        out = os.path.join(job.folder, "disk.img")
        if disks.free_space(job.folder) < job.src.size:
            job.message = "msg_image_no_room"
            return

        def work():
            try:
                job.store.join(out)
                job.message = "msg_image_done"
                job._log("Image file made: " + out)
            except (ValueError, OSError) as e:
                job.message = "msg_image_no_room"
                job._log(f"Could not make the image file: {e}")

        job.message = "msg_image_running"
        job._log("Making one image file...")
        job.thread = threading.Thread(target=work, name="disk-rescue-image", daemon=True)
        job.thread.start()

    def _rescue_dir(self):
        if not self._job.folder:
            raise RescueError("no_place", "Pick a safe place first.")
        return self._job.folder

    # --- language, self-test, window close ------------------------------------------------------
    def get_language(self):
        return settings.language()

    def set_language(self, code):
        settings.set_language(code if code in settings.LANGUAGES else "en")

    def selftest(self, page_drawn):
        """--selftest: the page calls this once it has drawn a status. Then the window closes."""
        self._selftest = page_drawn is True
        if self._window:
            t = threading.Timer(0.5, self._window.destroy)
            t.daemon = True
            t.start()
        return self._selftest

    def on_closing(self):
        """False keeps the window open: while work runs, the page shows the Pause dialog instead (R23)."""
        job = self._job
        if job.thread and job.thread.is_alive():
            job.ask_pause = True
            return False
        return True


def _writable(folder):
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False
