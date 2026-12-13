"""Find the partitions on the rescue copy: MBR (with the extended chain), GPT, or one file system
that fills the whole disk ("superfloppy"). Garbage or unread (zero) sectors give [], never an error."""
import struct

SECTOR = 512
MAX_LOGICAL = 64
EXTENDED = (0x05, 0x0F, 0x85)


def fs_of(boot):
    """File system named by a boot sector, or None (FAT12 and unknown ones are ignored)."""
    if len(boot) < 512 or boot[510:512] != b"\x55\xaa":
        return None
    if boot[3:11] == b"NTFS    ":
        return "ntfs"
    if boot[3:11] == b"EXFAT   ":
        return "exfat"
    if boot[0x52:0x5A] == b"FAT32   ":
        return "fat32"
    if boot[0x36:0x3E] == b"FAT16   ":
        return "fat16"
    return None


def _entries(sector):
    """[(type, first_lba, sectors)] x4, or None when a boot flag is not 0 or 0x80 (not a table)."""
    rows = []
    for i in range(4):
        e = sector[446 + 16 * i:462 + 16 * i]
        if e[0] not in (0, 0x80):
            return None
        rows.append((e[4], *struct.unpack("<II", e[8:16])))
    return rows


def _gpt(read, size):
    h = read(SECTOR, SECTOR)
    if h[:8] != b"EFI PART":
        return None
    lba, count, esz = struct.unpack("<QII", h[72:88])
    if esz < 128 or esz > 4096 or not 0 < count <= 1024 or lba * SECTOR >= size:
        return None
    table = read(lba * SECTOR, count * esz)
    out = []
    for i in range(count):
        e = table[i * esz:i * esz + 128]
        if len(e) < 128 or not any(e[:16]):
            continue
        first, last = struct.unpack("<QQ", e[32:48])
        if last >= first and first * SECTOR < size:
            out.append((first * SECTOR, (last - first + 1) * SECTOR))
    return out


def _mbr(read, size, rows):
    """[(start, size)] and the scheme ("gpt" when a protective entry leads to a valid GPT)."""
    out = []
    for kind, lba, n in rows:
        if not kind or not n or not lba or lba * SECTOR >= size:
            continue
        if kind == 0xEE:
            g = _gpt(read, size)
            if g is not None:
                return g, "gpt"
            continue
        if kind not in EXTENDED:
            out.append((lba * SECTOR, n * SECTOR))
            continue
        cur, seen = lba, set()
        while cur not in seen and len(seen) < MAX_LOGICAL and cur * SECTOR < size:
            seen.add(cur)
            ebr = read(cur * SECTOR, SECTOR)
            if ebr[510:512] != b"\x55\xaa":
                break
            e1 = ebr[446:462]
            e2 = ebr[462:478]
            rel, cnt = struct.unpack("<II", e1[8:16])
            if e1[4] and rel and cnt:
                out.append(((cur + rel) * SECTOR, cnt * SECTOR))
            nrel = struct.unpack("<I", e2[8:12])[0]
            if e2[4] not in EXTENDED or not nrel:
                break
            cur = lba + nrel
    return out, "mbr"


def find_partitions(read, size):
    """[{number, start, size, fs, scheme}] in table order. read(pos, n) -> bytes (zeros if unread)."""
    try:
        mbr = read(0, SECTOR)
        if fs_of(mbr):                         # a boot sector at 0 means no table at all
            return [dict(number=1, start=0, size=size, fs=fs_of(mbr), scheme="none")]
        rows = _entries(mbr)
        if mbr[510:512] != b"\x55\xaa" or rows is None:
            return []
        found, scheme = _mbr(read, size, rows)
        return [dict(number=i + 1, start=s, size=n, fs=fs_of(read(s, SECTOR)), scheme=scheme)
                for i, (s, n) in enumerate(found)]
    except Exception:                          # garbage on a failing disk must never stop the scan
        return []


def boot_ranges(parts):
    """The first 4 KiB of each partition: enough to name its file system."""
    return [(p["start"], 4096) for p in parts]
