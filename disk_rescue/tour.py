"""--demo --tour: the real window on the demo disk walks steps 1 to 5 by itself (about 25 s), for
screen recordings. It clicks the page's own buttons; the only api change is the save folder (no dialog).

The save folder is a temp folder shown under a free drive letter (subst), so no PC user name or
real path shows in the window. Reads are slowed only here (SlowSource), so the work is seen moving."""
import os
import shutil
import subprocess
import tempfile
import time

from .copier import FileSource

TITLE = "Disk Rescue (tour)"
WIDTH, HEIGHT = 900, 1032          # a 1920 x 1080 screen's work area; the video pads it to 4:5
RATE = 2_000_000                   # bytes a second, plus PAUSE per read: pass 1 takes about 3 s and
PAUSE = 0.025                      # trimming the bad spot (256 small reads) about 7 s, so step 4 shows
ZOOM = 1.15                        # the files coming in; ZOOM keeps the text readable on a phone
SUBST = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "subst.exe")


class SlowSource(FileSource):
    """The demo disk read at `rate` bytes a second, like a tired disk. Tour only, never the real app."""

    def __init__(self, path, size, bad=(), rate=RATE, pause=PAUSE, sleep=time.sleep):
        super().__init__(path, size, bad)
        self.rate, self.pause, self.sleep = rate, pause, sleep

    def read(self, pos, n):
        self.sleep(self.pause + n / self.rate)
        return super().read(pos, n)


def free_letter(exists=os.path.exists):
    """The first drive letter from D: up that nothing uses, or None."""
    return next((c + ":" for c in "DEFGHIJKLMNOPQRSTUVWXY" if not exists(c + ":\\")), None)


class Place:
    """A temp folder shown as <letter>:\\Rescue. close() removes the letter and the folder."""

    def __init__(self):
        self.real = tempfile.mkdtemp(prefix="disk-rescue-tour-")
        os.makedirs(os.path.join(self.real, "Rescue"))
        self.letter = free_letter()
        if self.letter and subprocess.run([SUBST, self.letter, self.real], capture_output=True).returncode == 0:
            self.path = self.letter + "\\Rescue"
        else:
            self.letter, self.path = None, os.path.join(self.real, "Rescue")

    def close(self):
        if self.letter:
            subprocess.run([SUBST, self.letter, "/D"], capture_output=True)
        shutil.rmtree(self.real, ignore_errors=True)


def run(window, api, mark=print):
    """Drives the page on a timer. mark(name) is printed for each still the video needs."""
    t0 = time.time()
    js = window.evaluate_js

    def at(name):
        mark(f"tour {name} {time.time():.2f} +{time.time() - t0:.1f}s")

    def wait(cond, limit=30):
        end = time.time() + limit
        while not cond() and time.time() < end:
            time.sleep(0.1)

    def click(sel):
        js(f"document.querySelector({sel!r}).click()")

    state = lambda: api._job.state
    if not window.events.loaded.wait(30):
        return
    js(f"lang = 'en'; applyLang(); document.documentElement.style.zoom = '{ZOOM}';")   # English, not saved
    wait(lambda: js("document.getElementById('s1-next').disabled") is False, 10)
    at("step1")
    time.sleep(2)
    click("#s1-next")
    wait(lambda: state() == "pick_place")
    time.sleep(0.8)
    click("#pick-folder")
    wait(lambda: js("!document.getElementById('s2-next').disabled") is True, 10)
    at("step2")
    time.sleep(2)
    click("#s2-next")
    wait(lambda: state() == "ticking")
    wait(lambda: js("!!document.querySelector('#tree input')") is True, 10)
    time.sleep(1)
    for name in ("Holiday 2023", "Wedding"):
        js(f"[...document.querySelectorAll('#tree .fold')].find(r => r.querySelector('.nm').textContent === "
           f"{name!r}).querySelector('input').click()")
        time.sleep(0.7)
    time.sleep(0.8)
    at("1-tick-folders")
    time.sleep(0.7)
    click("#s3-start")
    wait(lambda: state() == "rescuing")
    time.sleep(3.5)
    at("2-rescue")
    time.sleep(0.5)
    click("#det")
    time.sleep(3.5)
    at("3-details")
    wait(lambda: state() == "done", 60)
    time.sleep(2.5)
    at("4-results")
    time.sleep(1.5)
    window.destroy()
