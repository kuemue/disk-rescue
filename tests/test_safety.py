"""R1: the broken disk is only ever read. (R2 system disk left out and R3 save folder on the broken disk
are in test_disks.py and test_main.py.)"""
import ctypes
import hashlib
import os
import re

import pytest

from disk_rescue import copier, disks
from disk_rescue.copier import FileSource
from disk_rescue.demo.disk import IDENT, demo_disk
from disk_rescue.job import Job

SRC = os.path.join(os.path.dirname(__file__), "..", "disk_rescue")
GENERIC_READ, OPEN_EXISTING, INVALID = 0x80000000, 3, ctypes.c_void_p(-1).value
# Modules that open or read the broken disk. store.py, files.py and photos.py write only to the save folder.
# The only writes on the disk side, all into the rescue folder: rescue.map (copier), rescue.json and
# rescue-log.txt (job). A new write here must be checked by hand, then listed.
ALLOWED = {"copier.py": ["open(tmp, 'w'"],
           "job.py": ['open(os.path.join(self.folder, "rescue-log.txt"), "a"', 'open(path + ".tmp", "w"']}
DISK_SIDE = ["copier.py", "disks.py", "partitions.py", "fs_ntfs.py", "fs_fat.py", "fs_common.py", "job.py"]


class Fn:
    """A kernel32 function: takes restype and argtypes like ctypes does, records its calls."""

    def __init__(self, calls, result=0):
        self.calls, self.result = calls, result

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class Recorder:
    """Stands in for kernel32: records CreateFileW and refuses every open."""

    def __init__(self, *a, **k):
        self.opens = []
        self.CreateFileW = Fn(self.opens, INVALID)

    def __getattr__(self, name):
        return Fn([])

    @property
    def calls(self):
        return [(c[1], c[4]) for c in self.opens]    # (access, disposition)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_raw_disk_opens_read_only(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(copier, "k32", rec)
    assert copier.RawDiskSource(r"\\.\PhysicalDrive9", {"size": 1, "serial": "", "model": ""}).open() is False

    seen = []
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: seen.append(Recorder()) or seen[-1])
    with pytest.raises(OSError):
        disks.identity(r"\\.\PhysicalDrive9")
    calls = rec.calls + seen[0].calls
    assert calls and all(c == (GENERIC_READ, OPEN_EXISTING) for c in calls)


def test_demo_rescue_leaves_the_disk_unchanged(tmp_path):
    disk = demo_disk(str(tmp_path / "disk"))
    with open(disk.path, "rb") as f:
        before = hashlib.sha256(f.read()).hexdigest()
    job = Job(piece=4 << 20)
    job.set_disk(FileSource(disk.path, disk.size, bad=disk.bad), IDENT)
    job.set_place(str(tmp_path / "save"))
    try:
        job.start_scan()
        assert job.join(30) and job.state == "ticking"
        job.set_ticks([job.status()["tree"][0]["path"]])
        for step in (job.start_rescue, job.rescue_rest, job.find_photos):
            step()
            assert job.join(30) and job.state == "done", job.message
    finally:
        job.close()
    with open(disk.path, "rb") as f:
        assert hashlib.sha256(f.read()).hexdigest() == before


def test_no_write_access_anywhere_on_the_disk_side():
    for name in os.listdir(SRC):
        if name.endswith(".py"):
            text = open(os.path.join(SRC, name), encoding="utf-8").read()
            assert "GENERIC_WRITE" not in text and "0x40000000" not in text, name
            assert "GENERIC_ALL" not in text, name
            for call in re.findall(r"CreateFileW\(([^)]*)\)", text):
                assert "GENERIC_READ" in call, (name, call)
    write_mode = re.compile(r"""open\([^\n]*?,\s*["'](?:[wax]b?\+?|r\+b?|rb\+)["']""")
    for name in DISK_SIDE:
        text = open(os.path.join(SRC, name), encoding="utf-8").read()
        hits = [m.group(0) for m in write_mode.finditer(text)]
        assert hits == ALLOWED.get(name, []), (name, hits)
