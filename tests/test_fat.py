import calendar
import os
import random
import struct

import pytest

from disk_rescue.demo.fat_image import make_exfat, make_fat16, make_fat32
from disk_rescue.fs_fat import ExfatReader, FatReader

OFF = 1 << 20
SIZE = 48 << 20


def data(path, n):
    return bytes((i * 7 + len(path)) % 251 for i in range(n))


PATHS = {
    "README.TXT": 900,
    "empty.txt": 0,
    "Holiday 2023\\beach.jpg": 10000,
    "Holiday 2023\\Hari Raya di kampung nenek 2023.jpg": 5000,
    "Wedding\\喜宴 Majlis Perkahwinan Siti & Ahmad.jpg": 7000,
    "Documents\\notes.txt": 120,
    "Documents\\big.bin": 30000,
    "Documents\\Letters\\Surat kepada bank.txt": 300,
}
TREE = {p: data(p, n) for p, n in PATHS.items()}
FOLDERS = {"Holiday 2023", "Wedding", "Documents", "Documents\\Letters"}


def build(tmp_path, maker, **kw):
    path = tmp_path / "disk.img"
    with open(path, "w+b") as f:
        got = maker(f, OFF, SIZE, TREE, **kw)
    return path, got


def reader(cls, path, state=None, read=None):
    fh = open(path, "rb")

    def rd(pos, n):
        fh.seek(pos)
        return fh.read(n).ljust(n, b"\0")

    return cls(read or rd, OFF, state or (lambda p, n: {'+': n}), part_size=SIZE,
               fat_time=calendar.timegm), rd


def assemble(e, rd):
    out = bytearray(e.size)
    for fo, pos, n in e.extents:
        out[fo:fo + n] = rd(pos, n)
    return bytes(out)


def check_all(r, rd, got, mtime=1577934246.0, skip=()):
    ents = {e.path: e for e in r.entries()}
    assert {p for p, e in ents.items() if e.is_dir} == FOLDERS
    assert not any(p.split("\\")[-1] in (".", "..") for p in ents)
    for p, content in TREE.items():
        if p in skip:
            continue
        e = ents[p]
        assert (e.size, e.mtime) == (len(content), mtime), p
        assert e.extents == got[p], p
        assert assemble(e, rd) == content, p
    return ents


@pytest.mark.parametrize("maker,cls,kind", [(make_fat32, FatReader, "FAT32"), (make_fat16, FatReader, "FAT16"),
                                            (make_exfat, ExfatReader, "exFAT")])
def test_reads_every_file(tmp_path, maker, cls, kind):
    path, got = build(tmp_path, maker, fragment=("Documents\\big.bin",))
    r, rd = reader(cls, path)
    assert r.ok and r.cluster == 4096
    assert r.label == f"Partition 1, {kind}, 50 MB"
    check_all(r, rd, got)
    assert len(got["Documents\\big.bin"]) > 1     # really fragmented
    metas = r.meta_ranges()
    assert metas[0][0] == OFF


def test_fat_time_two_second_steps_and_exfat_keeps_odd_second(tmp_path):
    path, got = build(tmp_path, make_fat32, mtime=1577934247.0)
    check_all(*reader(FatReader, path), got, mtime=1577934246.0)
    path, got = build(tmp_path, make_exfat, mtime=1577934247.0)
    check_all(*reader(ExfatReader, path), got, mtime=1577934247.0)


def test_deleted_entries_skipped(tmp_path):
    path, got = build(tmp_path, make_fat32)
    img = bytearray(path.read_bytes())
    i = img.index(b"NOTES   TXT")          # short name with lower-case bits, no long name
    img[i] = 0xE5
    path.write_bytes(img)
    ents = check_all(*reader(FatReader, path), got, skip={"Documents\\notes.txt"})
    assert "Documents\\notes.txt" not in ents

    path, got = build(tmp_path, make_exfat)
    img = bytearray(path.read_bytes())
    i = img.index(b"\xc1\x00" + "notes.txt".encode("utf-16le"))
    for k in (i - 64, i - 32, i):           # file, stream, name entries: clear the in-use bit
        img[k] &= 0x7F
    path.write_bytes(img)
    ents = check_all(*reader(ExfatReader, path), got, skip={"Documents\\notes.txt"})
    assert "Documents\\notes.txt" not in ents


def test_folder_loop_stops(tmp_path):
    path, got = build(tmp_path, make_fat32, loop=True)
    r, rd = reader(FatReader, path)
    ents = check_all(r, rd, got)
    assert len(r.entries()) == len(ents)       # every file listed once


def test_broken_chain(tmp_path):
    path, got = build(tmp_path, make_fat32, broken=("Documents\\big.bin",))
    assert got["Documents\\big.bin"] is None
    r, rd = reader(FatReader, path)
    ents = check_all(r, rd, got, skip={"Documents\\big.bin"})
    e = ents["Documents\\big.bin"]
    assert e.extents is None and e.note == "broken chain" and e.size == 30000


def test_bad_fat1_sector_uses_fat2(tmp_path):
    path, got = build(tmp_path, make_fat32, fragment=("Documents\\big.bin",))
    r0, rd = reader(FatReader, path)
    bad = (r0.fat1, 512)

    def state(p, n):
        hit = max(0, min(p + n, bad[0] + bad[1]) - max(p, bad[0]))
        return {'+': n - hit, '*': hit}

    def read(p, n):
        b = bytearray(rd(p, n))
        lo, hi = max(p, bad[0]), min(p + n, bad[0] + bad[1])
        if lo < hi:
            b[lo - p:hi - p] = bytes(hi - lo)
        return bytes(b)

    r, _ = reader(FatReader, path, state=state, read=read)
    check_all(r, rd, got)
    # FAT 2's matching sector is asked for while it is still not tried
    want = r._fat_ranges()
    assert (r.fat2, 512) in want


def test_exfat_no_fat_chain(tmp_path):
    p = "Holiday 2023\\beach.jpg"
    path, got = build(tmp_path, make_exfat, contiguous=(p,))
    r, rd = reader(ExfatReader, path)
    ents = check_all(r, rd, got)
    first = (got[p][0][1] - r.data) // r.cluster + 2
    fat = rd(r.fat1 + first * 4, 4)
    assert struct.unpack("<I", fat)[0] == 0   # no chain on disk: read only through the NoFatChain flag
    assert ents[p].valid == 10000


@pytest.mark.parametrize("maker,cls", [(make_fat32, FatReader), (make_exfat, ExfatReader)])
def test_needs_progression(tmp_path, maker, cls):
    path, got = build(tmp_path, maker)
    marked = []

    def state(p, n):
        hit = sum(max(0, min(p + n, a + m) - max(p, a)) for a, m in marked)
        return {'+': hit, '?': n - hit}

    r, rd = reader(cls, path, state=state)

    def read(p, n):
        b = bytearray(n)
        real = rd(p, n)
        for a, m in marked:
            lo, hi = max(p, a), min(p + n, a + m)
            if lo < hi:
                b[lo - p:hi - p] = real[lo - p:hi - p]
        return bytes(b)

    r.read = read
    assert not r.ok
    steps = []
    while (want := r.needs()):
        steps.append(want)
        marked.extend(want)
        assert len(steps) < 10
    full, _ = reader(cls, path)
    root = full._root(set())[0][0]

    def covers(step, pos):
        return any(a <= pos < a + n for a, n in step)

    assert steps[0] == [(OFF, 4096)]
    assert covers(steps[1], full.fat1)
    assert covers(steps[2], root)
    assert len(steps) == 5                      # boot, FAT, root, level 1 folders, Letters
    assert r.ok
    check_all(r, rd, got)                       # metadata only came from marked ranges


def test_garbage_never_raises(tmp_path):
    rnd = random.Random(5)
    path = tmp_path / "junk.img"
    path.write_bytes(bytes(rnd.randrange(256) for _ in range(OFF + 65536)))
    for cls in (FatReader, ExfatReader):
        r, _ = reader(cls, path)
        assert r.ok is False
        assert r.entries() == [] and r.needs() == []
        r.meta_ranges()

    # a valid volume whose folders and FAT are scribbled over still parses without raising
    path, _ = build(tmp_path, make_fat32)
    img = bytearray(path.read_bytes())
    r, _ = reader(FatReader, path)
    for start in (r.fat1, r.data):
        img[start:start + 65536] = os.urandom(65536)
    path.write_bytes(img)
    r, _ = reader(FatReader, path)
    r.entries()
    r.needs()


def test_lying_boot_sector_is_refused(tmp_path):
    """A damaged boot sector that claims a volume bigger than its partition is not trusted (memory guard)."""
    for maker, cls, field in ((make_fat32, FatReader, (32, "<I")), (make_exfat, ExfatReader, (72, "<Q"))):
        path, _ = build(tmp_path, maker)
        img = bytearray(path.read_bytes())
        off, fmt = field
        assert reader(cls, path)[0].ok
        img[OFF + off:OFF + off + struct.calcsize(fmt)] = struct.pack(fmt, (1 << 31) - 1)
        path.write_bytes(img)
        assert not reader(cls, path)[0].ok, cls


def test_huge_folder_entry_is_capped(tmp_path):
    from disk_rescue.fs_fat import DIR_MAX
    path, _ = build(tmp_path, make_exfat)
    r, _ = reader(ExfatReader, path)
    r.maxc = 1 << 30                       # pretend the volume is huge: only the folder cap applies
    ranges = r._dir_ranges(2, 1 << 40, True, set())
    assert sum(n for _, n in ranges) == DIR_MAX
