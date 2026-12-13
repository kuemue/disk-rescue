"""The five steps on one worker thread: pick the disk, pick a safe place, quick scan, rescue, results.

The rescue folder <save>\\Disk Rescue - <model> <serial>\\ holds copy\\ (the Store), rescue.map,
rescue.json (written whole, then swapped in), rescue-log.txt (every line appended as it happens),
Files\\ (one folder per partition), rescue-list.csv and Found photos\\.
"""
import collections
import hashlib
import json
import os
import threading
import time

from . import __version__, disks, files, photos
from .copier import PASSES, Copier, Map, RawDiskSource, RescueError, Stopped, clip
from .fs_common import not_tried
from .fs_fat import ExfatReader, FatReader
from .fs_ntfs import NtfsReader
from .partitions import boot_ranges, find_partitions
from .store import PIECE, Store

ROUNDS = 10              # quick scan rounds before the file tables count as read
# Trim and scrape too: passes 1 and 2 jump about 1 MB past a bad spot, and one bad block must not hide
# a whole file table. Only the small table areas are in the domain, so this stays quick.
SCAN_PASSES = ("1", "2", "trim", "scrape")
SQUARES = 800            # disk map squares (R20)
STEADY = 300             # seconds of reading before a time left is shown (R19)
START = 64 << 10         # first bytes compared before "Continue" (R13)
MIB = 1 << 20
LOG_LINES = 200
READERS = {"ntfs": NtfsReader, "exfat": ExfatReader, "fat32": FatReader, "fat16": FatReader}
STEP = {"pick_disk": 1, "pick_place": 2, "scanning": 3, "ticking": 3, "rescuing": 4, "paused": 4, "done": 5}
ACTIONS = (None, "scan", "rescue", "rest", "photos")
PHOTO_EXT = (".jpg", ".jpeg", ".png", ".heic", ".mp4", ".mov")
PASS_NO = {"3": "5"}     # the window counts R18's passes 1..5: pass 3 is the fifth; trim, scrape show as text
COLOR = {"+": "g", "*": "y", "/": "y", "-": "r", "?": "n"}


def rescue_folder(save_folder, ident):
    """<save>\\Disk Rescue - <model> <serial>: one folder per disk, so Continue finds it again."""
    name = files.clean_name(f"Disk Rescue - {ident.get('model', '')} {ident.get('serial', '')}".strip())
    return os.path.join(os.path.abspath(save_folder), name)


def open_disk(path):
    """A real disk for Job.set_disk: (RawDiskSource, identity). Its open() refuses any other disk."""
    ident = disks.identity(path)
    return RawDiskSource(path, ident), ident


class Job:
    def __init__(self, *, piece=PIECE, refind=None):
        self.piece, self.refind = piece, refind
        self.stop = threading.Event()
        self.lines = collections.deque(maxlen=LOG_LINES)
        self.state, self.step, self.message = "pick_disk", 1, None
        self.src = self.ident = self.disk = None
        self.folder = self.store = self.map = self.cop = self.thread = None
        self.mode, self.ticks, self.action, self.pass_i = None, [], None, 0
        self.parts = None                    # [(reader, entries)] once the file tables are read
        self.tree = self.summary = None
        self.ask_pause = False                # set by the window (closing it); opens the Pause dialog
        self.past = {"drops": 0, "errors": 0}
        self.files_ready = self.files_total = self.photos_ready = 0

    # --- steps 1 and 2 -------------------------------------------------------------------------
    def set_disk(self, source, ident, info=None):
        """source: a copier Source (RawDiskSource from open_disk, FileSource in tests and the demo).
        ident: disks.identity() of it. info: {"name", "size", "bus"} for the window."""
        self.src, self.ident = source, dict(ident)
        self.disk = info or {"name": ident.get("model", ""), "size": source.size, "bus": ""}
        self._set("pick_place")

    def set_place(self, save_folder):
        """Opens the rescue folder. True when it continues an earlier rescue of this same disk."""
        folder = rescue_folder(save_folder, self.ident)
        old = None
        if os.path.exists(os.path.join(folder, "rescue.json")):
            old = load_state(os.path.join(folder, "rescue.json"))
            if not (disks.same_disk(old["disk"], self.ident) and self._same_start(folder)):
                raise RescueError("other_disk", "This folder holds the rescue of a different disk. "
                                                "Pick another folder. Nothing was changed.")
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.store = Store(os.path.join(folder, "copy"), self.src.size, piece=self.piece)
        if old:
            self.mode, self.ticks, self.action, self.pass_i = old["mode"], old["ticks"], old["action"], old["pass_i"]
            self._log("Continuing the last rescue of this disk.")
            self._set("paused" if self.action else "pick_place")
        self._save_state()
        return bool(old)

    def _same_start(self, folder):
        """R13: the first 64 KiB the copy holds equal a fresh read (USB bridges may report no serial)."""
        map_path = os.path.join(folder, "rescue.map")
        if not os.path.exists(map_path):
            return True
        self.map = Map.load(map_path, self.src.size)
        n = min(START, self.src.size)
        if self.map.state_at(0, n).get("+", 0) < n:
            return True
        st = Store(os.path.join(folder, "copy"), self.src.size, piece=self.piece)
        mine = st.read(0, n)
        st.close()
        if not self.src.open():
            return False
        try:
            data, _ = self.src.read(0, n)
        finally:
            self.src.close()
        return data is None or data == mine   # a failing first sector does not block it; identity matched

    # --- the calls from the window ---------------------------------------------------------------
    def start_scan(self):
        self._start("scan")

    def set_ticks(self, paths):
        """Tree paths: a partition label, or label + "\\" + folder path inside it."""
        self.ticks = [p for p in paths if isinstance(p, str)]
        self.files_total = sum(not e.is_dir for r, ents in self.parts or [] for e in self._chosen(r.label, ents))
        self._save_state()

    def start_rescue(self):
        if self.state == "paused":            # "Continue the last rescue" (R13) carries on where it stopped
            return self.resume()
        self.pass_i = 0
        self._start("rescue")

    def rescue_rest(self):
        self.pass_i = 0
        self._start("rest")

    def find_photos(self):
        self._start("photos")

    def pause(self):
        """Stops at the next safe point; the copier saves the map, then the state becomes paused."""
        self.stop.set()

    def resume(self):
        self.ask_pause = False
        if self.state in ("paused", "error") and self.action:
            self._start(self.action)

    def join(self, timeout=None):
        """True when no work is running."""
        if self.thread:
            self.thread.join(timeout)
        return not (self.thread and self.thread.is_alive())

    def close(self, timeout=30):
        self.pause()
        self.join(timeout)
        if self.store:
            self.store.close()

    # --- worker --------------------------------------------------------------------------------
    def _start(self, action):
        if self.thread and self.thread.is_alive():
            raise RescueError("busy", "Still working. Pause first, or wait for it to finish.")
        if self.store is None:
            raise RescueError("no_place", "Pick a safe place first.")
        self.action, self.message = action, "msg_photos_running" if action == "photos" else None
        self.stop.clear()
        self._set("scanning" if action == "scan" else "rescuing")
        self._save_state()
        self.thread = threading.Thread(target=self._work, name="disk-rescue-job", daemon=True)
        self.thread.start()

    def _work(self):
        try:
            if self.cop:
                self.past = {k: self.past[k] + getattr(self.cop, k) for k in self.past}
            self.cop = None
            self.cop = Copier(self.src, self.store, self.map_path, log=self._log, stop=self.stop,
                              refind=self.refind)
            self.map = self.cop.map
            if self.action == "scan":
                self._find_files()
                self._set("ticking")
                return
            if self.parts is None:            # continuing: the file tables are already in the copy
                self._find_files()
            if self.action == "photos":
                self._photos()
            else:
                self._passes(rest=self.action == "rest")
            self._set("done")
        except Stopped:
            self._log("Paused. Everything read so far is saved.")
            self._set("paused")
        except RescueError as e:
            self.message = e.text
            self._log(e.text)
            self._set("error")
        except Exception as e:                # never die silently on a worker thread
            self.message = "Something went wrong. Everything read so far is saved. Try Continue."
            self._log(f"Error: {e!r}")
            self._set("error")
        finally:
            if self.cop:
                self.cop.close()
            self._save_state()

    def _find_files(self):
        """Scan rounds: read what the partition tables and file system readers ask for, until stable."""
        size = self.src.size
        for rnd in range(ROUNDS + 1):
            asked = [(0, min(MIB, size))]

            def rec(pos, n):
                asked.append((pos, n))
                return self.store.read(pos, n)

            parts = find_partitions(rec, size)
            readers = [READERS[p["fs"]](self.store.read, p["start"], self._st, number=p["number"],
                                        part_size=p["size"]) for p in parts if p["fs"] in READERS]
            need = not_tried(self._st, asked + boot_ranges(parts) + [r for rd in readers for r in rd.needs()])
            if not need or rnd == ROUNDS:
                break
            self._log(f"Quick scan, round {rnd + 1}: reading {sum(n for _, n in need) / 1e6:.1f} MB "
                      f"of partition and file tables.")
            self.cop.domain = need
            self.cop.run(SCAN_PASSES)
        self.parts = [(r, ents) for r in readers if r.ok and (ents := r.entries())]
        self.mode = "folders" if self.parts else "disk"
        self.tree = [_tree(r.label, ents) for r, ents in self.parts]   # [] = whole-disk mode (R17)
        self._log(f"Quick scan done: {len(self.parts)} partition(s) found." if self.parts else
                  "No partition on this disk could be read. The whole disk can be copied.")

    def _passes(self, rest):
        folders = self.mode == "folders"
        if rest:
            self.ticks = [r.label for r, _ in self.parts or []]
        for i in range(self.pass_i, len(PASSES)):
            self.cop.domain = self._domain() if folders and not rest else None
            self.cop.run((PASSES[i],))
            if folders:
                self._take_out()              # R22: ready files after each pass
            self.pass_i = i + 1
            self._save_state()
        self.pass_i = 0
        if folders:
            self._results()
        self._log("Rescue finished.")

    def _domain(self):
        out = []
        for r, ents in self.parts:
            out += r.meta_ranges()
            out += [(p, n) for e in self._chosen(r.label, ents) if e.extents for _, p, n in e.extents]
        return out

    def _chosen(self, label, ents):
        subs = []
        for t in self.ticks:
            if t == label:
                return ents
            if t.startswith(label + "\\"):
                subs.append(t[len(label) + 1:].strip("\\").lower())
        return [e for e in ents if any(e.path.lower() == s or e.path.lower().startswith(s + "\\") for s in subs)]

    def _take_out(self):
        self.parts = [(r, r.entries() or ents) for r, ents in self.parts]   # more of the tables may be read now
        root = os.path.join(self.folder, "Files")
        ready = total = 0
        for r, ents in self.parts:
            chosen = self._chosen(r.label, ents)
            c = files.take_out(chosen, self.store.read, self._st, root, r.label, self.stop, log=self._log)
            if c["stopped"]:
                raise Stopped()
            fl = [e for e in chosen if not e.is_dir]
            total += len(fl)
            ready += sum(files.file_state(e, self._st)[0] == "saved" for e in fl)
        self.files_ready, self.files_total = ready, total
        self._log(f"{ready} of {total} files ready in the Files folder.")

    def _results(self):
        """R25 table per ticked folder, and rescue-list.csv with every file under the ticks."""
        rows = []
        for r, ents in self.parts:
            subs = ["" if t == r.label else t[len(r.label) + 1:] for t in self.ticks
                    if t == r.label or t.startswith(r.label + "\\")]
            if subs:
                for row in files.results(ents, self._st, subs):
                    row["folder"] = r.label + ("\\" + row["folder"] if row["folder"] else "")
                    rows.append(row)
        self.summary = []
        for t in self.ticks:
            c = collections.Counter(row["result"] for row in rows
                                    if (row["folder"] + "\\").lower().startswith(t.lower() + "\\"))
            n = sum(c.values())
            hurt = c["partly"] + c["lost"]
            verdict = "saved" if not hurt else "mostly" if hurt * 10 <= n else "many_lost"
            self.summary.append({"folder": t, "saved": c["saved"], "partly": c["partly"], "lost": c["lost"],
                                 "state": verdict})
        files.save_list(rows, os.path.join(self.folder, "rescue-list.csv"))

    def _photos(self):
        owned = [(p, n) for _, ents in self.parts or [] for e in ents if e.extents for _, p, n in e.extents]
        c = photos.find_photos(self.store.read, self._st, self.map.regions("+"), owned,
                               os.path.join(self.folder, "Found photos"), self._known(), self.stop,
                               lambda done, total: None)
        if self.stop.is_set():
            raise Stopped()
        self.photos_ready = sum(c[k] for k in ("jpeg", "png", "mp4", "mov", "heic"))
        self._log(f"Found {self.photos_ready} lost photos and videos.")
        self.message = "msg_photos_done"

    def _known(self):
        """(size, sha256) of photos already taken out, so find_photos skips exact copies."""
        known = set()
        for dp, _, names in os.walk(files._long(os.path.join(self.folder, "Files"))):
            for name in names:
                if name.lower().endswith(PHOTO_EXT):
                    p = os.path.join(dp, name)
                    with open(p, "rb") as f:
                        known.add((os.path.getsize(p), hashlib.file_digest(f, "sha256").hexdigest()))
        return known

    # --- state, log, status ----------------------------------------------------------------------
    @property
    def map_path(self):
        return os.path.join(self.folder, "rescue.map")

    def _st(self, pos, n):
        return self.map.state_at(pos, n)

    def _set(self, state):
        self.state = state
        if state != "error":
            self.step = 3 if state == "paused" and self.action == "scan" else STEP[state]

    def _log(self, line):
        line = time.strftime("%H:%M:%S ") + line
        self.lines.append(line)
        if self.folder:
            try:
                with open(os.path.join(self.folder, "rescue-log.txt"), "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass                      # a full save drive must not stop the rescue over a log line

    def _save_state(self):
        if not self.folder:
            return
        path = os.path.join(self.folder, "rescue.json")
        data = {"app": __version__, "disk": self.ident, "mode": self.mode, "ticks": self.ticks,
                "step": self.step, "state": self.state, "action": self.action, "pass_i": self.pass_i}
        try:
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(path + ".tmp", path)
        except OSError as e:
            self._log(f"Could not save rescue.json: {e}")

    def status(self):
        cop, m, message = self.cop, self.map, self.message
        if cop:
            s = cop.stats()
            got = {"saved": s["rescued"], "bad": s["bad"], "not_read": s["not_tried"]}
            details = {"pass": PASS_NO.get(s["pass_"], s["pass_"]), "pos": s["pos"], "speed_mbs": round(s["rate"] / 1e6, 2),
                       "errors": self.past["errors"] + s["errors"]}
            left = None
            if self.state == "rescuing" and s["rate"] > 0 and cop.clock() - cop.t0 >= STEADY:
                left = int(s["not_tried"] / s["rate"])
            drops = self.past["drops"] + s["drops"]
            if s["waiting"]:
                message = "msg_dropped"
        else:
            got = {"saved": m.total("+"), "bad": m.size - m.total("+") - m.total("?"), "not_read": m.total("?")} \
                if m else {"saved": 0, "bad": 0, "not_read": 0}
            details = {"pass": "", "pos": 0, "speed_mbs": 0.0, "errors": self.past["errors"]}
            left, drops = None, self.past["drops"]
        details["squares"] = self._squares()
        return {"step": self.step, "state": self.state, "message": message, "ask_pause": self.ask_pause, "disk": self.disk,
                "files_ready": self.files_ready, "files_total": self.files_total,
                "photos_ready": self.photos_ready, "bytes": got, "time_left_s": left, "drops": drops,
                "details": details, "log": list(self.lines),
                "tree": self.tree if self.step == 3 else None,
                "results": self.summary if self.step == 5 else None}

    def _squares(self):
        """800 letters, one per 1/800 of the disk. The worst status inside a square wins, so one bad
        sector still shows: r bad, y retry later, b ticked and not read yet, n not tried, g saved."""
        m, cop = self.map, self.cop
        if m is None:
            return "n" * SQUARES
        size, blocks = m.size, [tuple(b) for b in list(m.b)]   # a copy: the worker changes the map
        seen = [set() for _ in range(SQUARES)]

        def add(p, n, c):
            end, i = p + n, min(p * SQUARES // size, SQUARES - 1)
            while i < SQUARES and p < end:
                hi = min(end, (i + 1) * size // SQUARES)
                if hi > p:
                    seen[i].add(c)
                    p = hi
                i += 1

        for p, n, x in blocks:
            add(p, n, COLOR[x])
        dom = cop.domain if cop else None
        if dom is not None:
            for p, n in clip([(p, n) for p, n, x in blocks if x == "?"], dom):
                add(p, n, "b")
        out = [next((c for c in "rybn" if c in s), "g") if s else "n" for s in seen]
        if cop and self.state in ("scanning", "rescuing"):
            out[min(cop.pos * SQUARES // size, SQUARES - 1)] = "b"
        return "".join(out)


def _tree(label, ents):
    """{name, path, files, size, children} per folder; path is what set_ticks takes."""
    root = {"name": label, "path": label, "files": 0, "size": 0, "children": []}
    nodes = {"": root}

    def node(rel):
        if rel not in nodes:
            parent, _, name = rel.rpartition("\\")
            nodes[rel] = {"name": name, "path": label + "\\" + rel, "files": 0, "size": 0, "children": []}
            node(parent)["children"].append(nodes[rel])
        return nodes[rel]

    for e in ents:
        if e.is_dir:
            node(e.path)
            continue
        rel = e.path.rpartition("\\")[0]
        while True:
            n = node(rel)
            n["files"] += 1
            n["size"] += e.size
            if not rel:
                break
            rel = rel.rpartition("\\")[0]
    return root


def load_state(path):
    """rescue.json, checked: it is read back from a folder the person picked."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        ok = (isinstance(d.get("disk"), dict) and d.get("mode") in (None, "folders", "disk")
              and isinstance(d.get("ticks"), list) and all(isinstance(t, str) for t in d["ticks"])
              and d.get("action") in ACTIONS and type(d.get("pass_i")) is int and 0 <= d["pass_i"] <= len(PASSES))
    except (OSError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise RescueError("state", "The saved progress file in this folder is damaged. "
                                   "Pick another folder. Nothing was changed.")
    return d
