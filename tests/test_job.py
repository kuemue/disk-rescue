import json
import os
import random

import pytest

from disk_rescue.copier import FileSource, RescueError
from disk_rescue.demo import write_gpt, write_mbr
from disk_rescue.demo.fat_image import make_exfat
from disk_rescue.demo.ntfs_image import make_ntfs
from disk_rescue.demo.photo_bytes import photo_bytes
from disk_rescue.files import clean_name
from disk_rescue.job import Job

MIB = 1 << 20
DISK = 40 * MIB
OFF = MIB
PART = 32 * MIB
PHOTO_AT = OFF + PART - 2 * MIB       # free space inside the partition, for Find lost photos
BLK = 4096
IDENT = {"size": DISK, "serial": "TEST0001", "model": "Fake Disk"}
TREE = {
    "Photos\\keep.jpg": random.Random(1).randbytes(64 << 10),
    "Photos\\half.jpg": random.Random(2).randbytes(64 << 10),
    "Photos\\gone.jpg": random.Random(3).randbytes(8 << 10),
    "Other\\x.bin": random.Random(4).randbytes(64 << 10),
}
PHOTO = photo_bytes("jpeg", 50_000, "2019:05:06 10:11:12", seed=9)
STATUS_KEYS = {"step", "state", "message", "disk", "files_ready", "files_total", "photos_ready", "bytes",
               "time_left_s", "drops", "details", "log", "tree", "results", "ask_pause"}


def make_disk(tmp_path, kind, name="disk.img"):
    """A fake disk with planted bad spots: keep.jpg Saved, half.jpg one bad 4 KiB block, gone.jpg Lost."""
    path = str(tmp_path / name)
    with open(path, "w+b") as f:
        f.truncate(DISK)
        if kind == "ntfs":
            got = {p: ext for p, (_, ext) in make_ntfs(f, OFF, PART, TREE).items()}
            write_gpt(f, [(OFF, PART, "ntfs")])
        else:
            got = make_exfat(f, OFF, PART, TREE)
            write_mbr(f, [(OFF, PART, "exfat")])
        f.seek(PHOTO_AT)
        f.write(PHOTO)
    half = got["Photos\\half.jpg"][0][1] + 2 * BLK
    other = got["Other\\x.bin"][0][1] + BLK
    bad = [(half, half + BLK), (other, other + BLK)] + [(p, p + n) for _, p, n in got["Photos\\gone.jpg"]]
    return path, bad, got


class PausingSource(FileSource):
    """Pauses the job once, on read number pause_at."""
    job, pause_at = None, None

    def read(self, pos, n):
        if self.pause_at is not None and self.reads >= self.pause_at:
            self.pause_at = None
            self.job.pause()
        return super().read(pos, n)


def new_job(tmp_path, src, ident=IDENT):
    job = Job(piece=4 * MIB)
    job.set_disk(src, ident)
    assert job.status()["state"] == "pick_place"
    job.set_place(str(tmp_path / "save"))
    return job


def wait(job, state):
    assert job.join(20)
    assert job.state == state, (job.state, job.message, list(job.lines)[-5:])
    with open(os.path.join(job.folder, "rescue.json"), encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["state"] == state and saved["disk"] == IDENT


def check_status(job):
    st = job.status()
    assert set(st) == STATUS_KEYS
    sq = st["details"]["squares"]
    assert len(sq) == 800 and set(sq) <= set("gyrnb")
    assert st["log"]
    return st


def photos_node(st):
    part = st["tree"][0]
    return part, next(c for c in part["children"] if c["name"] == "Photos")


@pytest.mark.parametrize("kind", ["ntfs", "exfat"])
def test_scan_tick_rescue_rest_photos(tmp_path, kind):
    path, bad, got = make_disk(tmp_path, kind)
    job = new_job(tmp_path, FileSource(path, DISK, bad=bad))
    try:
        job.start_scan()
        wait(job, "ticking")
        st = check_status(job)
        part, photos = photos_node(st)
        assert (photos["files"], photos["size"]) == (3, (64 + 64 + 8) << 10)
        assert part["files"] == 4

        job.set_ticks([photos["path"]])
        assert job.files_total == 3
        job.start_rescue()
        wait(job, "done")
        st = check_status(job)
        assert st["step"] == 5
        assert st["results"] == [{"folder": photos["path"], "saved": 1, "partly": 1, "lost": 1,
                                  "state": "many_lost"}]
        assert (st["files_ready"], st["files_total"]) == (1, 3)
        out = os.path.join(job.folder, "Files", clean_name(part["name"]))
        with open(os.path.join(out, "Photos", "keep.jpg"), "rb") as f:
            assert f.read() == TREE["Photos\\keep.jpg"]
        want = bytearray(TREE["Photos\\half.jpg"])
        want[2 * BLK:3 * BLK] = bytes(BLK)
        with open(os.path.join(out, "Photos", "half (partly saved).jpg"), "rb") as f:
            assert f.read() == want
        assert not os.path.exists(os.path.join(out, "Photos", "gone.jpg"))
        assert not os.path.exists(os.path.join(out, "Other"))
        x = got["Other\\x.bin"][0]
        assert job.map.state_at(x[1], x[2]).get("?") == x[2]          # unticked data was not read
        assert os.path.exists(os.path.join(job.folder, "rescue-list.csv"))
        with open(os.path.join(job.folder, "rescue-log.txt"), encoding="utf-8") as f:
            assert len(f.read().splitlines()) >= 3

        job.rescue_rest()
        wait(job, "done")
        st = check_status(job)
        assert st["bytes"]["not_read"] == 0
        assert [r["folder"] for r in st["results"]] == [part["name"]]
        assert (st["results"][0]["partly"], st["results"][0]["lost"]) == (2, 1)
        assert os.path.exists(os.path.join(out, "Other", "x (partly saved).bin"))

        job.find_photos()
        wait(job, "done")
        assert job.status()["photos_ready"] == 1 and job.status()["message"] == "msg_photos_done"
        with open(os.path.join(job.folder, "Found photos", "2019", "2019-05-06_1.jpg"), "rb") as f:
            assert f.read() == PHOTO
    finally:
        job.close()


def test_blank_disk_is_copied_whole(tmp_path):
    path = str(tmp_path / "blank.img")
    with open(path, "wb") as f:
        f.truncate(DISK)
    job = new_job(tmp_path, FileSource(path, DISK, bad=[(5 * MIB, 5 * MIB + BLK)]))
    try:
        job.start_scan()
        wait(job, "ticking")
        st = check_status(job)
        assert job.mode == "disk" and st["tree"] == [] and st["message"] is None
        job.start_rescue()
        wait(job, "done")
        st = check_status(job)
        assert st["bytes"] == {"saved": DISK - BLK, "bad": BLK, "not_read": 0}
        assert "r" in st["details"]["squares"] and "n" not in st["details"]["squares"]
        assert not os.path.exists(os.path.join(job.folder, "Files"))
    finally:
        job.close()


def test_pause_then_resume_finishes(tmp_path):
    path, bad, _ = make_disk(tmp_path, "ntfs")
    src = PausingSource(path, DISK, bad=bad)
    job = new_job(tmp_path, src)
    src.job = job
    try:
        job.start_scan()
        wait(job, "ticking")
        job.set_ticks([photos_node(job.status())[1]["path"]])
        src.pause_at = src.reads + 3
        job.start_rescue()
        wait(job, "paused")
        assert job.status()["step"] == 4 and job.status()["results"] is None
        job.ask_pause = True
        job.start_rescue()                    # "Continue" while paused carries on from the map
        assert job.ask_pause is False
        wait(job, "done")
        r = job.status()["results"][0]
        assert (r["saved"], r["partly"], r["lost"]) == (1, 1, 1)
    finally:
        job.close()


def test_continue_only_on_the_same_disk(tmp_path):
    path, bad, _ = make_disk(tmp_path, "exfat")
    job = new_job(tmp_path, FileSource(path, DISK, bad=bad))
    job.start_scan()
    wait(job, "ticking")
    job.close()

    other, _, _ = make_disk(tmp_path, "ntfs", name="other.img")      # same size, serial and model
    with pytest.raises(RescueError) as e:
        new_job(tmp_path, FileSource(other, DISK))
    assert e.value.code == "other_disk"
    with pytest.raises(RescueError):
        new_job(tmp_path, FileSource(path, DISK), ident={**IDENT, "size": DISK - MIB})

    again = Job(piece=4 * MIB)
    again.set_disk(FileSource(path, DISK, bad=bad), IDENT)
    try:
        assert again.set_place(str(tmp_path / "save")) is True
        assert again.state == "paused"
        again.resume()
        wait(again, "ticking")
        assert photos_node(again.status())[1]["files"] == 3
    finally:
        again.close()
