"""The readers judged by real disks: three 64 MiB disks made by Windows itself (format, diskpart) on a
GitHub runner (plan task 1b). Each runs the whole job: scan, tick everything, rescue, compare every file
with the manifest. A second run plants bad spots and checks Saved / Partly saved / Lost."""
import gzip
import hashlib
import json
import os
import time

import pytest

from disk_rescue.copier import FileSource
from disk_rescue.files import _long, clean_name, file_state
from disk_rescue.job import Job

HERE = os.path.join(os.path.dirname(__file__), "fixtures")
NAMES = ["ntfs-mbr", "exfat-gpt", "fat32-mbr"]
FOOTER = 512                     # a fixed VHD is the raw disk plus a 512-byte "conectix" footer
BLK = 4096
SYSTEM = "system volume information\\"   # Windows adds its own files here (WPSettings.dat)


def raw_disk(tmp_path, name):
    data = gzip.open(os.path.join(HERE, name + ".vhd.gz")).read()
    assert data[-FOOTER:-FOOTER + 8] == b"conectix"
    path = str(tmp_path / (name + ".img"))
    with open(path, "wb") as f:
        f.write(data[:-FOOTER])
    with open(os.path.join(HERE, name + ".json"), encoding="utf-8") as f:
        return path, len(data) - FOOTER, json.load(f)


def run(tmp_path, path, size, bad=(), save="save"):
    ident = {"size": size, "serial": "FIXTURE", "model": "Real Disk"}
    job = Job(piece=16 << 20)
    job.set_disk(FileSource(path, size, bad=bad), ident)
    job.set_place(str(tmp_path / save))
    job.start_scan()
    assert job.join(60) and job.state == "ticking", (job.state, job.message)
    tree = job.status()["tree"]
    assert len(tree) == 1
    job.set_ticks([tree[0]["path"]])
    job.start_rescue()
    assert job.join(120) and job.state == "done", (job.state, job.message)
    return job, tree[0]


def mtime_ok(got, want, fs):
    if fs != "fat32":
        return abs(got - want) <= 1
    # FAT32 keeps the wall clock of the PC that wrote it (the runner, on UTC) and has 2 s steps.
    # The app reads it as this PC's local time, so on a PC outside UTC the number moves by its offset.
    return min(abs(got - want), abs(got - time.mktime(time.gmtime(want)))) <= 2


@pytest.mark.parametrize("name", NAMES)
def test_every_file_comes_out_whole(tmp_path, name):
    path, size, man = raw_disk(tmp_path, name)
    job, part = run(tmp_path, path, size)
    try:
        listed = {e.path: e for r, ents in job.parts for e in ents if not e.is_dir}
        want = len(man["files"]) + sum(p.lower().startswith(SYSTEM) for p in listed)
        assert part["files"] == want
        out = os.path.join(job.folder, "Files", clean_name(part["name"]))
        for f in man["files"]:
            e = listed[f["path"]]
            assert e.size == f["size"], f["path"]
            assert mtime_ok(e.mtime, f["mtime"], man["fs"]), (f["path"], e.mtime, f["mtime"])
            assert file_state(e, job._st)[0] == "saved", f["path"]
            if "�" in f["path"]:
                continue                     # a name Windows stored with a broken character: checked below
            with open(_long(os.path.join(out, f["path"])), "rb") as g:   # some paths pass 260 letters
                assert hashlib.sha256(g.read()).hexdigest() == f["sha256"], f["path"]
        frag = listed["Documents\\fragmented.bin"]
        assert len(frag.extents) >= man["fragmented_extents"]
        r = job.status()["results"][0]
        assert (r["saved"], r["partly"], r["lost"], r["state"]) == (want, 0, 0, "saved")
        on_disk = sum(len(fs) for _, _, fs in os.walk(_long(out)))
        assert on_disk == want  # the broken-character name came out too, cleaned
    finally:
        job.close()


def alone(listed, meta):
    """A file whose 4 KiB blocks hold nothing else. The app reads in 4 KiB steps, and FAT32 here has
    512-byte clusters, so a bad block on a small file's tail would also hit its neighbours."""
    def blocks(ranges):
        return {b for p, n in ranges for b in range(p // BLK, -(-(p + n) // BLK))}
    for path in sorted(listed):
        e = listed[path]
        mine = blocks((p, n) for _, p, n in e.extents or [])
        others = blocks(meta) | blocks((p, n) for q, f in listed.items() if q != path
                                       for _, p, n in f.extents or [])
        if e.size >= BLK and path != "Documents\\big.bin" and mine and not mine & others:
            return path
    raise AssertionError("no file stands alone")


@pytest.mark.parametrize("name", NAMES)
def test_bad_spots_give_partly_saved_and_lost(tmp_path, name):
    path, size, man = raw_disk(tmp_path, name)
    clean, _ = run(tmp_path, path, size, save="first")
    listed = {e.path: e for r, ents in clean.parts for e in ents if not e.is_dir}
    meta = [m for r, _ in clean.parts for m in r.meta_ranges()]
    clean.close()

    big = listed["Documents\\big.bin"].extents[0]
    mid = (big[1] + big[2] // 2) // BLK * BLK
    bad = [(mid, mid + BLK)]                                              # one block inside big.bin
    gone = alone(listed, meta)
    bad += [(p // BLK * BLK, -(-(p + n) // BLK) * BLK) for _, p, n in listed[gone].extents]  # all of one file
    job, _ = run(tmp_path, path, size, bad=bad, save="second")
    try:
        got = {e.path: e for r, ents in job.parts for e in ents if not e.is_dir}
        assert file_state(got["Documents\\big.bin"], job._st)[0] == "partly"
        assert file_state(got[gone], job._st)[0] == "lost"
        r = job.status()["results"][0]
        assert (r["saved"], r["partly"], r["lost"]) == (len(listed) - 2, 1, 1)
        out = os.path.join(job.folder, "Files", clean_name(job.status()["results"][0]["folder"]))
        assert os.path.exists(_long(os.path.join(out, "Documents", "big (partly saved).bin")))
        assert not os.path.exists(_long(os.path.join(out, gone)))
    finally:
        job.close()

    # A bad block in the middle of the file tables: the job still finishes, and every file it can
    # still name is counted once as Saved, Partly saved or Lost.
    table = sorted(meta, key=lambda m: m[1])[-1]
    spot = (table[0] + table[1] // 2) // BLK * BLK
    job, _ = run(tmp_path, path, size, bad=[(spot, spot + BLK)], save="third")
    try:
        r = job.status()["results"][0]
        named = sum(not e.is_dir for _, ents in job.parts for e in ents)
        assert r["saved"] + r["partly"] + r["lost"] == named
    finally:
        job.close()
