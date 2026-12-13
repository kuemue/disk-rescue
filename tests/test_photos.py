import hashlib
import os
import threading

from disk_rescue.demo.photo_bytes import photo_bytes
from disk_rescue.photos import find_photos

MIB = 1024 * 1024


def build(tmp_path):
    disk = bytearray(b"\0" * (3 * MIB + 500_000))
    planted = {}

    def put(name, pos, data):
        disk[pos:pos + len(data)] = data
        planted[name] = (pos, data)

    put("jpg_2019", MIB - 20_000, photo_bytes("jpeg", 50_000, "2019:05:06 10:11:12", seed=1))
    put("jpg_nodate", 100_000, photo_bytes("jpeg", 30_000, None, seed=2))
    put("png", 300_000, photo_bytes("png", 40_000, seed=3))
    put("mp4", 1_500_000, photo_bytes("mp4", 60_000, seed=4))
    put("mov", 1_700_000, photo_bytes("mov", 70_000, seed=5))
    put("heic", 2 * MIB - 40_000, photo_bytes("heic", 80_000, seed=6))
    put("tiny", 2_500_000, photo_bytes("jpeg", 10_000, seed=7))
    put("known", 2_700_000, photo_bytes("jpeg", 25_000, seed=8))
    put("owned", 2_800_000, photo_bytes("jpeg", 26_000, seed=9))
    put("partial", 2_900_000, photo_bytes("jpeg", 27_000, seed=10))
    disk[400_000:400_010] = b"\xff\xd8\xff\0\0\0JUNK12"
    return disk, planted


def run(tmp_path, stop_set=False):
    disk, planted = build(tmp_path)
    bad = (2_910_000, 100)

    def read(pos, n):
        return bytes(disk[pos:pos + n])

    def state_at(pos, n):
        lo, hi = max(pos, bad[0]), min(pos + n, bad[0] + bad[1])
        q = max(0, hi - lo)
        return {"+": n - q, "?": q}

    known_data = planted["known"][1]
    known = {(len(known_data), hashlib.sha256(known_data).hexdigest())}
    owned = [(2_800_000, 26_000)]
    stop = threading.Event()
    if stop_set:
        stop.set()
    calls = []
    out = tmp_path / "out"
    res = find_photos(read, state_at, [(0, len(disk))], owned, str(out), known, stop,
                      lambda d, t: calls.append((d, t)))
    return res, planted, out, calls


def test_finds_everything(tmp_path):
    res, planted, out, calls = run(tmp_path)
    assert res["jpeg"] == 2
    assert res["png"] == 1 and res["mp4"] == 1 and res["mov"] == 1 and res["heic"] == 1
    assert res["years"] == {2019: 1}
    assert res["no_date"] == 5
    assert res["skipped_small"] == 1
    assert res["skipped_known"] == 1
    saved = {}
    for root, _, files in os.walk(out):
        for f in files:
            assert not f.endswith(".part")
            with open(os.path.join(root, f), "rb") as fh:
                saved[os.path.relpath(os.path.join(root, f), out).replace("\\", "/")] = fh.read()
    assert saved["2019/2019-05-06_1.jpg"] == planted["jpg_2019"][1]
    expected = {planted[k][1] for k in ("jpg_2019", "jpg_nodate", "png", "mp4", "mov", "heic")}
    assert set(saved.values()) == expected
    nodate = [k for k in saved if k.startswith("No date/found_")]
    assert len(nodate) == 5 and len(saved) == 6
    assert calls and calls[-1][0] == calls[-1][1]


def test_stop_before_start(tmp_path):
    res, _, out, calls = run(tmp_path, stop_set=True)
    assert res["jpeg"] == 0 and res["png"] == 0 and res["no_date"] == 0
    assert not out.exists() or not any(os.scandir(out))
