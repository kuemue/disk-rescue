import io
import struct
import uuid
import zlib

from disk_rescue.demo import write_gpt, write_mbr
from disk_rescue.demo.ntfs_image import make_ntfs

MIB = 1 << 20


def disk(size=8 * MIB):
    return io.BytesIO(bytes(size))


def test_mbr_signature_and_type_bytes():
    f = disk()
    write_mbr(f, [(MIB, MIB, "ntfs"), (2 * MIB, MIB, "fat32"), (3 * MIB, MIB, "fat16")])
    b = f.getvalue()
    assert b[510:512] == b"\x55\xaa"
    assert [b[446 + 16 * i + 4] for i in range(3)] == [0x07, 0x0C, 0x06]
    assert struct.unpack("<II", b[446 + 8:446 + 16]) == (MIB // 512, MIB // 512)


def test_mbr_extended_points_to_ebr_with_logical_ntfs():
    f = disk()
    write_mbr(f, [(3 * MIB, MIB, "extended-ntfs")])
    b = f.getvalue()
    assert b[446 + 4] == 0x0F
    ext_lba = struct.unpack("<I", b[446 + 8:446 + 12])[0]
    ebr = b[ext_lba * 512:ext_lba * 512 + 512]
    assert ebr[510:512] == b"\x55\xaa" and ebr[446 + 4] == 0x07
    rel = struct.unpack("<I", ebr[446 + 8:446 + 12])[0]
    assert (ext_lba + rel) * 512 == 3 * MIB


def test_gpt_protective_mbr_crcs_and_entry_guid():
    f = disk()
    write_gpt(f, [(MIB, 2 * MIB, "exfat")])
    b = f.getvalue()
    assert b[446 + 4] == 0xEE and b[510:512] == b"\x55\xaa"
    h = bytearray(b[512:512 + 92])
    assert h[:8] == b"EFI PART"
    crc = struct.unpack("<I", h[16:20])[0]
    h[16:20] = bytes(4)
    assert zlib.crc32(h) == crc
    table = b[1024:1024 + 128 * 128]
    assert zlib.crc32(table) == struct.unpack("<I", b[512 + 88:512 + 92])[0]
    assert uuid.UUID(bytes_le=table[:16]) == uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7")
    assert struct.unpack("<QQ", table[32:48]) == (MIB // 512, 3 * MIB // 512 - 1)
    last = len(b) // 512 - 1
    assert b[last * 512:last * 512 + 8] == b"EFI PART"


def test_ntfs_boot_sector_fields():
    f = disk()
    make_ntfs(f, MIB, 4 * MIB, {"Documents\\a.txt": b"hi"})
    bs = f.getvalue()[MIB:MIB + 512]
    assert bs[3:11] == b"NTFS    "
    assert struct.unpack("<HB", bs[11:14]) == (512, 8)
    assert struct.unpack("<Q", bs[0x30:0x38])[0] == 2
    assert bs[0x40] == 0xF6
    assert struct.unpack("<Q", bs[0x28:0x30])[0] == 4 * MIB // 512 - 1
