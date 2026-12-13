import json
import os
import threading

import pytest

from disk_rescue import settings
from disk_rescue.__main__ import launch_plan
from disk_rescue.api import DEMO_NUMBER, Api
from disk_rescue.copier import FileSource, RescueError
from disk_rescue.demo.disk import IDENT, demo_disk
from disk_rescue.job import Job, rescue_folder
from disk_rescue.tour import SlowSource, free_letter


@pytest.fixture(autouse=True)
def appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))


def no_ps(command):
    return ""


def ps_on_disk(folder, number):
    """Get-Partition answer that puts folder's drive letter on disk `number`."""
    letter = os.path.splitdrive(str(folder))[0][0]
    return lambda command: json.dumps([{"DiskNumber": number, "DriveLetter": letter}])


class FakeWindow:
    def __init__(self):
        self.closed = threading.Event()

    def destroy(self):
        self.closed.set()


@pytest.mark.parametrize("argv, admin, plan", [
    ([], True, "window"), ([], False, "relaunch_admin"),
    (["--demo"], False, "demo"), (["--demo"], True, "demo"), (["--selftest"], False, "selftest"),
    (["--demo", "--tour"], False, "tour"), (["--tour"], False, "usage"), (["--demo", "--what"], False, "usage"),
    (["copy", "2", "D:\\R"], True, "copy"), (["copy", "2", "D:\\R"], False, "copy_refused"),
    (["copy", "2"], True, "usage"), (["--what"], True, "usage"),
])
def test_launch_plan(argv, admin, plan):
    assert launch_plan(argv, admin) == plan


def test_language_is_remembered():
    api = Api(demo=True, ps=no_ps)
    assert api.get_language() == "en"
    api.set_language("ms")
    assert Api(demo=True, ps=no_ps).get_language() == "ms"
    api.set_language("<script>")                  # anything else falls back to English
    assert settings.language() == "en"


def demo_api(tmp_path):
    api = Api(demo=True, ps=no_ps, job=Job(piece=4 << 20))
    assert api.list_disks() == [{"number": DEMO_NUMBER, "name": "Demo Disk (made up)", "size": IDENT["size"],
                                 "bus": "USB"}]
    api.pick_disk(DEMO_NUMBER)
    assert api.status()["step"] == 2
    save = tmp_path / "save"
    save.mkdir(exist_ok=True)
    return api, str(save)


def test_demo_walks_all_five_steps(tmp_path, monkeypatch):
    api, save = demo_api(tmp_path)
    place = api.check_place(save)
    assert place["ok"] and not place["same_disk"] and place["message"] is None
    assert place["needs"] >= IDENT["size"] and place["free"] > 0

    api.start_scan()
    assert api._job.join(20)
    st = api.status()
    assert (st["step"], st["state"]) == (3, "ticking")
    part = st["tree"][0]
    holiday = next(c for c in part["children"] if c["name"] == "Holiday 2023")
    assert holiday["files"] == 12

    api.set_ticks([holiday["path"]])
    api.start_rescue()
    assert api._job.join(20)
    st = api.status()
    assert (st["step"], st["state"]) == (5, "done")
    assert st["results"] == [{"folder": holiday["path"], "saved": 11, "partly": 1, "lost": 0, "state": "mostly"}]

    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    api.open_files()
    assert opened[-1].endswith("Files")
    assert api.save_list().endswith("rescue-list.csv")

    api.rescue_rest()
    assert api._job.join(20)
    results = api.status()["results"][0]
    assert (results["partly"], results["lost"]) == (2, 1)    # Budget has a bad block, VID_0002 is lost

    api.find_photos()
    assert api._job.join(20)
    assert api.status()["photos_ready"] == 1

    api.make_image()
    assert api._job.join(20)
    assert api.status()["message"] == "msg_image_done"
    folder = api._job.folder
    with open(os.path.join(folder, "disk.img"), "rb") as f, open(demo_disk(str(tmp_path / "again")).path, "rb") as g:
        img, disk = f.read(), g.read()
    assert len(img) == len(disk)
    api._job.close()

    again, _ = demo_api(tmp_path)              # R13: the same folder offers Continue
    assert again.check_place(save)["same_disk"] is True
    again.start_rescue()
    assert again._job.join(20)
    assert again.status()["step"] == 5
    again._job.close()


def test_place_refused(tmp_path):
    job = Job(piece=4 << 20)
    disk = demo_disk(str(tmp_path / "disk"))
    job.set_disk(FileSource(disk.path, disk.size, bad=disk.bad), IDENT)
    save = tmp_path / "save"
    save.mkdir()
    assert Api(job=job, ps=no_ps).check_place(str(tmp_path / "missing"))["message"] == "msg_not_writable"

    api = Api(job=job, ps=ps_on_disk(save, 3))
    api._number = 3                            # the broken disk is disk 3, and so is the save folder's drive
    r = api.check_place(str(save))
    assert (r["ok"], r["message"]) == (False, "msg_on_broken_disk")
    with pytest.raises(RescueError):
        api.start_scan()                       # nothing was accepted, so nothing starts

    folder = rescue_folder(str(save), IDENT)
    os.makedirs(folder)
    with open(os.path.join(folder, "rescue.json"), "w", encoding="utf-8") as f:
        json.dump({"disk": {**IDENT, "size": 1}, "mode": None, "ticks": [], "action": None, "pass_i": 0}, f)
    r = Api(job=job, ps=no_ps).check_place(str(save))
    assert not r["ok"] and "different disk" in r["message"]


def test_closing_the_window_asks_to_pause_first(tmp_path):
    api, save = demo_api(tmp_path)
    assert api.on_closing() is True            # nothing running: the window just closes
    api.check_place(save)
    api._open_place()
    hold = threading.Event()
    api._job.thread = threading.Thread(target=hold.wait, daemon=True)
    api._job.thread.start()
    win = api._window = FakeWindow()
    assert api.on_closing() is False
    assert api.status()["ask_pause"] is True
    api.pause()                                # the Pause button in the dialog that opened
    assert api.status()["ask_pause"] is False and api._job.stop.is_set()
    hold.set()
    assert win.closed.wait(5)                  # once the work stopped, the window closes itself
    api._job.close()


def test_selftest_closes_the_window():
    api = Api(demo=True, ps=no_ps)
    win = api._window = FakeWindow()
    assert api.selftest(True) is True and api._selftest is True
    assert win.closed.wait(5)
    assert Api(demo=True, ps=no_ps).selftest("yes") is False


def test_tour_reads_slowly_and_picks_its_folder(tmp_path):
    api = Api(demo=True, ps=no_ps, job=Job(piece=4 << 20), tour_place=str(tmp_path))
    assert api.pick_folder() == str(tmp_path)          # no dialog in the tour
    api.list_disks()
    api.pick_disk(DEMO_NUMBER)
    assert isinstance(api._job.src, SlowSource)
    assert not isinstance(Api(demo=True)._job.src, SlowSource)

    disk = demo_disk(str(tmp_path / "disk"))
    waits = []
    src = SlowSource(disk.path, disk.size, bad=disk.bad, rate=1_000_000, pause=0.1, sleep=waits.append)
    assert src.open()
    data, err = src.read(0, 500_000)
    src.close()
    assert (len(data), err, waits) == (500_000, 0, [0.6])


def test_free_letter():
    used = {"D:\\", "E:\\"}
    assert free_letter(lambda p: p in used) == "F:"
    assert free_letter(lambda p: True) is None
