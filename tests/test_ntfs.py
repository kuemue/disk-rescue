import io
import random

from disk_rescue.demo.ntfs_image import make_ntfs
from disk_rescue.fs_ntfs import NtfsReader

MIB = 1 << 20
PART = MIB
VOL = 3 * MIB
MTIME = 1577934246.0
UNICODE = "Documents\\Kenduri 婚礼 jemputan.txt"


def blob(n, seed):
    return random.Random(seed).randbytes(n)


TREE = {
    "Holiday 2023\\beach.jpg": blob(10000, 1),
    "Holiday 2023\\note.txt": b"Pantai Cenang, hari kedua.",
    "Wedding\\video.mp4": blob(20000, 2),
    "Wedding\\long.mov": blob(20000, 3),
    "Documents\\a\\b\\c\\d\\deep.txt": blob(5000, 4),
    UNICODE: blob(700, 5),
    **{f"Phone backup\\img_{i:02}.jpg": blob(1000, 10 + i) for i in range(12)},
}


class Copy:
    """A rescue copy: bytes plus a status per byte ('+' read, '?' not tried, '-' bad)."""
    def __init__(self, data, status=b"+"):
        self.data = data
        self.st = bytearray(status * len(data))

    def mark(self, pos, n, ch):
        self.st[pos:pos + n] = ch * n

    def state_at(self, pos, n):
        s = self.st[pos:pos + n]
        return {"+": s.count(b"+"), "?": s.count(b"?"), "-": s.count(b"-")}

    def read(self, pos, n):
        d, s = self.data[pos:pos + n], self.st[pos:pos + n]
        if s.count(b"+") == len(s):
            return d
        return bytes(b if c == 43 else 0 for b, c in zip(d, s))


def build(**kw):
    f = io.BytesIO(bytes(PART + VOL))
    made = make_ntfs(f, PART, VOL, TREE, mtime=MTIME, fragment=("Wedding\\video.mp4",),
                     extension=("Wedding\\long.mov",), **kw)
    return Copy(f.getvalue()), made


def reader(c):
    return NtfsReader(c.read, PART, c.state_at, number=2, part_size=VOL)


def rec_pos(rec):
    return PART + 2 * 4096 + rec * 1024        # MFT at LCN 2 when not fragmented


def content(c, e):
    if e.resident is not None:
        return e.resident
    out = bytearray(e.size)
    for fo, pos, n in e.extents:
        out[fo:fo + n] = c.read(pos, n)
    return bytes(out)


def by_path(entries):
    return {e.path: e for e in entries}


def test_every_planted_file_comes_back_with_size_mtime_and_bytes():
    c, _ = build()
    got = by_path(reader(c).entries())
    for p, data in TREE.items():
        e = got[p]
        assert (e.size, e.mtime, content(c, e)) == (len(data), MTIME, data), p


def test_reader_attributes():
    c, _ = build()
    r = reader(c)
    assert r.ok and r.cluster == 4096
    assert r.label == "Partition 2, NTFS, 3 MB"


def test_folders_listed_and_system_records_skipped():
    c, _ = build()
    got = by_path(reader(c).entries())
    assert got["Documents\\a\\b\\c\\d"].is_dir and got["Documents\\a\\b\\c\\d"].extents == []
    assert not any(p.startswith("$") for p in got)


def test_resident_file():
    c, made = build()
    e = by_path(reader(c).entries())["Holiday 2023\\note.txt"]
    assert e.resident == TREE["Holiday 2023\\note.txt"] and e.extents == [] and made[e.path][1] == []


def test_fragmented_file_has_two_extents_matching_the_image():
    c, made = build()
    e = by_path(reader(c).entries())["Wedding\\video.mp4"]
    assert len(e.extents) >= 2 and e.extents == made["Wedding\\video.mp4"][1]


def test_fragmented_mft_still_reads_everything():
    c, _ = build(mft_fragmented=True)
    got = by_path(reader(c).entries())
    assert all(content(c, got[p]) == d for p, d in TREE.items())


def test_deep_folder_and_unicode_name():
    c, _ = build()
    got = by_path(reader(c).entries())
    assert "Documents\\a\\b\\c\\d\\deep.txt" in got
    assert got[UNICODE].size == 700


def test_extension_record_runs_join_the_base():
    c, made = build()
    e = by_path(reader(c).entries())["Wedding\\long.mov"]
    assert e.extents == made["Wedding\\long.mov"][1] and len(e.extents) == 2


def test_needs_goes_boot_then_record0_then_mft_then_nothing():
    full, _ = build()
    c = Copy(full.data, b"?")
    r = reader(c)
    steps = []
    while (want := r.needs()) and len(steps) < 10:
        steps.append(want)
        for pos, n in want:
            c.mark(pos, n, b"+")
    assert steps[0] == [(PART, 4096)]
    assert steps[1] == [(rec_pos(0), 4096)]
    assert len(steps) == 3 and r.needs() == []
    assert {e.path for e in r.entries()} >= set(TREE)


def test_unreadable_record_named_by_folder_index():
    c, made = build()
    rec = made["Phone backup\\img_03.jpg"][0]
    c.mark(rec_pos(rec), 1024, b"-")
    e = by_path(reader(c).entries())["Phone backup\\img_03.jpg"]
    assert (e.extents, e.mtime, e.size, e.note) == (None, None, 1000, "name only (record unreadable)")


def test_unreadable_record_asks_for_folder_index_blocks():
    full, made = build()
    c = Copy(full.data, b"?")
    r = reader(c)
    for _ in range(3):
        for pos, n in r.needs():
            c.mark(pos, n, b"+")
    rec = made["Phone backup\\img_03.jpg"][0]
    c.mark(rec_pos(rec), 1024, b"-")
    want = r.needs()
    assert want and all(c.state_at(p, n)["?"] for p, n in want)


def test_torn_record_counts_as_unreadable():
    c, made = build()
    rec = made["Holiday 2023\\beach.jpg"][0]
    data = bytearray(c.data)
    data[rec_pos(rec) + 510] ^= 0xFF               # the update sequence no longer matches
    c.data = bytes(data)
    e = by_path(reader(c).entries())["Holiday 2023\\beach.jpg"]
    assert e.note == "name only (record unreadable)"


def test_bad_extension_record_gives_no_extents():
    c, made = build()
    rec = made["Wedding\\long.mov"][0] + 1
    c.mark(rec_pos(rec), 1024, b"-")
    e = by_path(reader(c).entries())["Wedding\\long.mov"]
    assert e.extents is None and e.note == "file table damaged"


def test_unresolvable_parent_goes_to_lost_and_found():
    c, made = build()
    deep = made["Documents\\a\\b\\c\\d\\deep.txt"][0]
    folder = deep - 1                                   # "Documents\a\b\c\d" was numbered just before
    data = bytearray(c.data)
    data[rec_pos(folder):rec_pos(folder) + 4] = b"XXXX"  # gone from the table, not named anywhere
    c.data = bytes(data)
    paths = {e.path for e in reader(c).entries()}
    assert f"Lost and found\\record {folder}\\deep.txt" in paths


def test_garbage_boot_sector_is_not_ok_and_needs_nothing():
    c = Copy(bytes(4 * MIB))
    r = reader(c)
    assert not r.ok and r.needs() == [] and r.entries() == []


def test_mft_run_off_the_partition_is_dropped():
    c, _ = build()
    r = reader(c)
    g = r._geometry()
    good = r._mft_runs(g)
    assert good
    r.part_size = 4096                     # now every MFT run lies past the partition end
    assert r._mft_runs(g) == [] and r.entries() == []


def test_negative_or_empty_mft_run_is_dropped(monkeypatch):
    import disk_rescue.fs_ntfs as m
    c, _ = build()
    r = reader(c)
    g = r._geometry()
    monkeypatch.setattr(m, "_runs_of", lambda a: [(-5, 10), (3, 0), (2, 4)])
    assert r._mft_runs(g) == [(2, 4)]
