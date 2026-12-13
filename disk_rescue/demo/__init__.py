"""Fake disks for tests and the demo mode: partition tables written by hand, 512-byte sectors.

demo_disk() is written elsewhere (it plants files and bad ranges into a FakeDisk); this module only
holds the FakeDisk shape and the partition-table writers it uses.
"""
import struct
import uuid
import zlib
from dataclasses import dataclass

SECTOR = 512
MIB = 1 << 20
BASIC_DATA = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
MBR_TYPE = {"ntfs": 0x07, "exfat": 0x07, "fat32": 0x0C, "fat16": 0x06}


@dataclass
class FakeDisk:
    path: str
    size: int
    bad: list[tuple[int, int]]
    files: dict[str, bytes]      # what was planted, path -> bytes, for tests to compare


def _entry(kind, lba, n):
    # status, CHS first (unused), type, CHS last (unused), first LBA, sector count
    return struct.pack("<B3sB3sII", 0, b"\xfe\xff\xff", kind, b"\xfe\xff\xff", lba, n)


def _sector_with(entries):
    s = bytearray(SECTOR)
    for i, e in enumerate(entries):
        s[446 + 16 * i:462 + 16 * i] = e
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def write_mbr(f, parts):
    """parts = [(start_byte, size_bytes, kind)]. For "extended-ntfs" (start, size) is the logical
    NTFS partition; its 0x0F container and EBR start 1 MiB before it."""
    entries = []
    for start, size, kind in parts:
        if kind == "extended-ntfs":
            ext = start - MIB
            assert ext > 0, "extended-ntfs needs 1 MiB free before it"
            entries.append(_entry(0x0F, ext // SECTOR, (size + MIB) // SECTOR))
            f.seek(ext)
            f.write(_sector_with([_entry(0x07, MIB // SECTOR, size // SECTOR)]))
        else:
            entries.append(_entry(MBR_TYPE[kind], start // SECTOR, size // SECTOR))
    f.seek(0)
    f.write(_sector_with(entries))


def _gpt_header(cur, backup, last_usable, entries_lba, entries_crc):
    h = bytearray(struct.pack(
        "<8sIIIIQQQQ16sQIII", b"EFI PART", 0x00010000, 92, 0, 0, cur, backup, 34, last_usable,
        uuid.UUID(int=0xD15C).bytes_le, entries_lba, 128, 128, entries_crc))
    h[16:20] = struct.pack("<I", zlib.crc32(h))
    return bytes(h) + bytes(SECTOR - len(h))


def write_gpt(f, parts):
    """parts = [(start_byte, size_bytes, kind)], all as basic data partitions. Disk size = f's size."""
    f.seek(0, 2)
    last = f.tell() // SECTOR - 1
    table = bytearray(128 * 128)
    for i, (start, size, kind) in enumerate(parts):
        name = kind.encode("utf-16-le")[:72]
        table[i * 128:(i + 1) * 128] = struct.pack(
            "<16s16sQQQ72s", BASIC_DATA.bytes_le, uuid.UUID(int=i + 1).bytes_le,
            start // SECTOR, (start + size) // SECTOR - 1, 0, name)
    crc = zlib.crc32(table)
    f.seek(0)
    f.write(_sector_with([_entry(0xEE, 1, min(last, 0xFFFFFFFF))]))
    f.write(_gpt_header(1, last, last - 33, 2, crc))
    f.write(table)
    f.seek((last - 32) * SECTOR)
    f.write(table)
    f.write(_gpt_header(last, 1, last - 33, last - 32, crc))
