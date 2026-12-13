import io
import os
import struct

from disk_rescue.demo import write_gpt, write_mbr
from disk_rescue.partitions import boot_ranges, find_partitions

MIB = 1 << 20
SIZE = 8 * MIB


def reader(f):
    b = f.getvalue()
    return lambda pos, n: b[pos:pos + n] + bytes(max(0, pos + n - len(b)))


def boot(at, f, kind):
    s = bytearray(512)
    if kind == "fat32":
        s[0x52:0x5A] = b"FAT32   "
    elif kind == "exfat":
        s[3:11] = b"EXFAT   "
    elif kind == "ntfs":
        s[3:11] = b"NTFS    "
    s[510:512] = b"\x55\xaa"
    f.seek(at)
    f.write(s)


def test_mbr_ntfs():
    f = io.BytesIO(bytes(SIZE))
    write_mbr(f, [(MIB, 2 * MIB, "ntfs")])
    boot(MIB, f, "ntfs")
    assert find_partitions(reader(f), SIZE) == [
        dict(number=1, start=MIB, size=2 * MIB, fs="ntfs", scheme="mbr")]


def test_mbr_fat32_boot_sector():
    f = io.BytesIO(bytes(SIZE))
    write_mbr(f, [(MIB, MIB, "fat32")])
    boot(MIB, f, "fat32")
    assert find_partitions(reader(f), SIZE)[0]["fs"] == "fat32"


def test_gpt_exfat():
    f = io.BytesIO(bytes(SIZE))
    write_gpt(f, [(MIB, 2 * MIB, "exfat")])
    boot(MIB, f, "exfat")
    assert find_partitions(reader(f), SIZE) == [
        dict(number=1, start=MIB, size=2 * MIB, fs="exfat", scheme="gpt")]


def test_extended_chain_finds_logical_partition():
    f = io.BytesIO(bytes(SIZE))
    write_mbr(f, [(MIB, MIB, "fat32"), (4 * MIB, MIB, "extended-ntfs")])
    boot(4 * MIB, f, "ntfs")
    ps = find_partitions(reader(f), SIZE)
    assert [(p["number"], p["start"], p["fs"]) for p in ps] == [(1, MIB, None), (2, 4 * MIB, "ntfs")]


def test_ebr_loop_stops():
    f = io.BytesIO(bytes(SIZE))
    write_mbr(f, [(4 * MIB, MIB, "extended-ntfs")])
    a = 3 * MIB                                 # EBR A -> EBR B (2 sectors on) -> EBR B again
    f.seek(a + 446 + 16)
    f.write(struct.pack("<B3sB3sII", 0, bytes(3), 0x05, bytes(3), 2, 1))
    ebr = f.getvalue()[a:a + 512]
    f.seek(a + 1024)
    f.write(ebr)
    ps = find_partitions(reader(f), SIZE)
    assert [p["start"] for p in ps] == [4 * MIB, 4 * MIB + 1024]


def test_superfloppy():
    f = io.BytesIO(bytes(SIZE))
    boot(0, f, "ntfs")
    assert find_partitions(reader(f), SIZE) == [
        dict(number=1, start=0, size=SIZE, fs="ntfs", scheme="none")]


def test_zero_and_garbage_disks_give_nothing():
    zero = io.BytesIO(bytes(SIZE))
    assert find_partitions(reader(zero), SIZE) == []
    for seed in range(20):
        g = bytearray(os.urandom(64 * 1024))
        g[510:512] = b"\x55\xaa"
        g[446:510] = os.urandom(64)
        find_partitions(reader(io.BytesIO(bytes(g))), SIZE)   # must not raise


def test_boot_ranges_are_first_4k():
    assert boot_ranges([dict(start=MIB), dict(start=0)]) == [(MIB, 4096), (0, 4096)]
