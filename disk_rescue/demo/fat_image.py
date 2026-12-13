"""Build small FAT16, FAT32 and exFAT volumes for the demo and the tests.

tree = {"Holiday 2023\\beach.jpg": bytes, ...}; folders are implied. Each maker writes a valid volume
into the open file f at byte `offset` and returns {path: [(file_offset, disk_pos, length)]} (None for a
`broken` path). Times are written from time.gmtime, so read them back with fat_time=calendar.timegm.
"""
import struct
import time

BPS = 512
_OK83 = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")


def _dirs(tree):
    """{folder path: [child paths]} with the root as "" and parents before children."""
    dirs = {"": []}
    for path in tree:
        parts = path.split("\\")
        for i in range(1, len(parts)):
            me = "\\".join(parts[:i])
            if me not in dirs:
                dirs[me] = []
                dirs["\\".join(parts[:i - 1])].append(me)
        dirs["\\".join(parts[:-1])].append(path)
    return dirs


def _dos(mtime):
    t = time.gmtime(mtime)
    return ((t.tm_year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday, \
        (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2), t.tm_sec % 2


def _extents(clusters, size, cpos, cluster):
    ext, fo = [], 0
    for c in clusters:
        n = min(cluster, size - fo)
        if n <= 0:
            break
        p = cpos(c)
        if ext and ext[-1][1] + ext[-1][2] == p:
            ext[-1] = (ext[-1][0], ext[-1][1], ext[-1][2] + n)
        else:
            ext.append((fo, p, n))
        fo += n
    return ext


class _Alloc:
    def __init__(self, count, first=2):
        self.next, self.last, self.used = first, count + 1, []

    def take(self, n, gap=False):
        out = []
        for _ in range(n):
            if self.next > self.last:
                raise ValueError("volume too small for this tree")
            out.append(self.next)
            self.next += 2 if gap else 1
        self.used += out
        return out


def _write_clusters(f, cpos, clusters, data, cluster):
    for k, c in enumerate(clusters):
        f.seek(cpos(c))
        f.write(data[k * cluster:(k + 1) * cluster].ljust(cluster, b"\0"))


# ---------------------------------------------------------------------------- FAT16 / FAT32
def _short(name, n):
    """(11-byte 8.3 name, case bits, needs long name)."""
    stem, ext = name.rsplit(".", 1) if "." in name[1:] else (name, "")
    fits = (1 <= len(stem) <= 8 and len(ext) <= 3 and all(c.upper() in _OK83 for c in stem + ext)
            and all(p in (p.upper(), p.lower()) for p in (stem, ext)))
    if fits:
        case = (0x08 if stem != stem.upper() else 0) | (0x10 if ext != ext.upper() else 0)
        return (stem.upper().ljust(8) + ext.upper().ljust(3)).encode("ascii"), case, False
    base = "".join(c for c in stem.upper() if c in _OK83)[:6] or "_"
    ext = "".join(c for c in ext.upper() if c in _OK83)[:3]
    return (f"{base}~{n}"[:8].ljust(8) + ext.ljust(3)).encode("ascii"), 0, True


def _lfn_sum(name11):
    s = 0
    for c in name11:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def _short_entry(name11, attr, case, first, size, mtime):
    d, t, _ = _dos(mtime)
    return name11 + bytes([attr, case, 0]) + struct.pack(
        "<HHHHHHHI", t, d, d, first >> 16, t, d, first & 0xFFFF, size)


def _fat_entries(name, n, attr, first, size, mtime):
    name11, case, lfn = _short(name, n)
    short = _short_entry(name11, attr, case, first, size, mtime)
    if not lfn:
        return short
    u = name.encode("utf-16le")
    if len(u) % 26:
        u = (u + b"\0\0").ljust(-(-len(u) // 26) * 26, b"\xff")
    chunks = [u[i:i + 26] for i in range(0, len(u), 26)]
    chk, out = _lfn_sum(name11), b""
    for k in range(len(chunks), 0, -1):
        c = chunks[k - 1]
        out += bytes([k | (0x40 if k == len(chunks) else 0)]) + c[:10] + bytes([0x0F, 0, chk]) \
            + c[10:22] + b"\0\0" + c[22:26]
    return out + short


def _slots(name):
    return 1 + (-(-len(name.encode("utf-16le")) // 26) if _short(name, 1)[2] else 0)


def _make_fat(f, offset, size, tree, cluster, mtime, fragment, loop, broken, fat32):
    spc, w = cluster // BPS, 4 if fat32 else 2
    res, nf, rootent = (32, 2, 0) if fat32 else (4, 2, 512)
    root_secs, total = rootent * 32 // BPS, size // BPS
    fatsz = 1
    while True:
        count = (total - res - nf * fatsz - root_secs) // spc
        need = -(-(count + 2) * w // BPS)
        if need <= fatsz:
            break
        fatsz = need
    data_sec = res + nf * fatsz + root_secs
    cpos = lambda c: offset + (data_sec + (c - 2) * spc) * BPS   # noqa: E731
    eoc = 0x0FFFFFFF if fat32 else 0xFFFF
    fat = [0] * (count + 2)
    fat[0], fat[1] = (0x0FFFFFF8, 0x0FFFFFFF) if fat32 else (0xFFF8, 0xFFFF)
    alloc, dirs, clus = _Alloc(count), _dirs(tree), {}

    def chain(cs):
        for a, b in zip(cs, cs[1:]):
            fat[a] = b
        fat[cs[-1]] = eoc

    for d, kids in dirs.items():
        if d == "" and not fat32:
            continue
        slots = (1 if d == "" else 2) + sum(_slots(k.split("\\")[-1]) for k in kids)
        clus[d] = alloc.take(-(-slots * 32 // cluster))
        chain(clus[d])
    if loop:
        sub = clus[next(d for d in dirs if d)]
        fat[sub[-1]] = sub[0]
    out = {}
    for path, data in tree.items():
        if not data:
            clus[path], out[path] = [], []
            continue
        clus[path] = cs = alloc.take(-(-len(data) // cluster), path in fragment)
        chain(cs)
        if path in broken:
            fat[cs[0]] = eoc
        out[path] = None if path in broken else _extents(cs, len(data), cpos, cluster)
        _write_clusters(f, cpos, cs, data, cluster)

    first = lambda p: (clus.get(p) or [0])[0]   # noqa: E731
    for d, kids in dirs.items():
        body = b""
        if d == "":
            body += _short_entry(b"DEMO       ", 0x08, 0, 0, 0, mtime)
        else:
            parent = "\\".join(d.split("\\")[:-1])
            body += _short_entry(b".          ", 0x10, 0, first(d), 0, mtime)
            body += _short_entry(b"..         ", 0x10, 0, first(parent) if parent else 0, 0, mtime)
        for n, k in enumerate(kids, 1):
            isdir = k in dirs
            body += _fat_entries(k.split("\\")[-1], n, 0x10 if isdir else 0x20, first(k),
                                 0 if isdir else len(tree[k]), mtime)
        if d == "" and not fat32:
            f.seek(offset + (res + nf * fatsz) * BPS)
            f.write(body.ljust(rootent * 32, b"\0"))
        else:
            _write_clusters(f, cpos, clus[d], body, cluster)

    boot = bytearray(BPS)
    boot[0:3] = b"\xeb\x58\x90" if fat32 else b"\xeb\x3c\x90"
    boot[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, BPS, spc, res, nf, rootent,
                     total if total < 0x10000 and not fat32 else 0, 0xF8, 0 if fat32 else fatsz,
                     63, 255, offset // BPS, 0 if total < 0x10000 and not fat32 else total)
    tail = 0x40 if fat32 else 0x24
    if fat32:
        struct.pack_into("<IHHIHH", boot, 36, fatsz, 0, 0, clus[""][0], 1, 6)
    boot[tail:tail + 26] = b"\x80\x00\x29" + struct.pack("<I", 0x1234ABCD) + b"NO NAME    " \
        + (b"FAT32   " if fat32 else b"FAT16   ")
    boot[510:512] = b"\x55\xaa"
    f.seek(offset)
    f.write(boot)
    if fat32:
        info = bytearray(BPS)
        struct.pack_into("<I", info, 0, 0x41615252)
        struct.pack_into("<IIII", info, 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF, 0)
        info[510:512] = b"\x55\xaa"
        for s in (1, 7):
            f.seek(offset + s * BPS)
            f.write(info)
        f.seek(offset + 6 * BPS)
        f.write(boot)
    table = struct.pack(f"<{len(fat)}{'I' if fat32 else 'H'}", *fat).ljust(fatsz * BPS, b"\0")
    for k in range(nf):
        f.seek(offset + (res + k * fatsz) * BPS)
        f.write(table)
    f.seek(offset + size - 1)
    f.write(b"\0")
    return out


def make_fat32(f, offset, size, tree, cluster=4096, mtime=1577934246.0, fragment=(), loop=False, broken=()):
    return _make_fat(f, offset, size, tree, cluster, mtime, fragment, loop, broken, True)


def make_fat16(f, offset, size, tree, cluster=4096, mtime=1577934246.0, fragment=(), loop=False, broken=()):
    return _make_fat(f, offset, size, tree, cluster, mtime, fragment, loop, broken, False)


# ---------------------------------------------------------------------------- exFAT
def _rot(chk, b, bits):
    return (((chk << (bits - 1)) | (chk >> 1)) + b) & ((1 << bits) - 1)


def _exfat_set(name, isdir, first, size, mtime, nofat):
    u = name.encode("utf-16le")
    nnames = -(-len(u) // 30)
    d, t, odd = _dos(mtime)
    ts = (d << 16) | t
    f = bytearray(32)
    f[0], f[1] = 0x85, 1 + nnames
    struct.pack_into("<H", f, 4, 0x10 if isdir else 0x20)
    struct.pack_into("<III", f, 8, ts, ts, ts)
    f[20], f[21], f[22:25] = odd * 100, odd * 100, b"\x80\x80\x80"   # UTC+0, offset valid
    nh = 0
    for ch in name.upper().encode("utf-16le"):
        nh = _rot(nh, ch, 16)
    s = bytearray(32)
    s[0], s[1], s[3] = 0xC0, 1 | (2 if nofat else 0), len(u) // 2
    struct.pack_into("<HHQIIQ", s, 4, nh, 0, size, 0, first, size)
    out = bytes(f) + bytes(s) + b"".join(
        b"\xc1\x00" + u[i:i + 30].ljust(30, b"\0") for i in range(0, len(u), 30))
    chk = 0
    for i, b in enumerate(out):
        if i not in (2, 3):
            chk = _rot(chk, b, 16)
    return out[:2] + struct.pack("<H", chk) + out[4:]


def make_exfat(f, offset, size, tree, cluster=4096, mtime=1577934246.0, fragment=(), contiguous=()):
    spc, total, fo = cluster // BPS, size // BPS, 24
    fl = 1
    while True:
        heap = -(-(fo + fl) // spc) * spc
        count = (total - heap) // spc
        need = -(-(count + 2) * 4 // BPS)
        if need <= fl:
            break
        fl = need
    cpos = lambda c: offset + (heap + (c - 2) * spc) * BPS   # noqa: E731
    fat = [0] * (count + 2)
    fat[0], fat[1] = 0xFFFFFFF8, 0xFFFFFFFF
    alloc, dirs, clus = _Alloc(count), _dirs(tree), {}

    def chain(cs):
        for a, b in zip(cs, cs[1:]):
            fat[a] = b
        fat[cs[-1]] = 0xFFFFFFFF

    bitmap_len = -(-count // 8)
    bm = alloc.take(-(-bitmap_len // cluster))
    up = alloc.take(1)
    chain(bm)
    chain(up)
    upcase = struct.pack("<128H", *(c - 32 if 97 <= c <= 122 else c for c in range(128)))
    for d, kids in dirs.items():
        n = (3 if d == "" else 0) + sum(2 + -(-len(k.split("\\")[-1].encode("utf-16le")) // 30) for k in kids)
        clus[d] = alloc.take(max(1, -(-n * 32 // cluster)))
        chain(clus[d])
    out = {}
    for path, data in tree.items():
        if not data:
            clus[path], out[path] = [], []
            continue
        clus[path] = cs = alloc.take(-(-len(data) // cluster), path in fragment)
        if path not in contiguous:
            chain(cs)
        out[path] = _extents(cs, len(data), cpos, cluster)
        _write_clusters(f, cpos, cs, data, cluster)

    for d, kids in dirs.items():
        body = b""
        if d == "":
            label = "DEMO".encode("utf-16le")
            body += bytes([0x83, len(label) // 2]) + label.ljust(30, b"\0")
            body += bytes([0x81]) + bytes(19) + struct.pack("<IQ", bm[0], bitmap_len)
            uchk = 0
            for b in upcase:
                uchk = _rot(uchk, b, 32)
            body += bytes([0x82, 0, 0, 0]) + struct.pack("<I", uchk) + bytes(12) \
                + struct.pack("<IQ", up[0], len(upcase))
        for k in kids:
            isdir = k in dirs
            first = (clus[k] or [0])[0]
            sz = len(clus[k]) * cluster if isdir else len(tree[k])
            body += _exfat_set(k.split("\\")[-1], isdir, first, sz, mtime, k in contiguous)
        _write_clusters(f, cpos, clus[d], body, cluster)

    bits = bytearray(bitmap_len)
    for c in alloc.used:
        bits[(c - 2) // 8] |= 1 << ((c - 2) % 8)
    _write_clusters(f, cpos, bm, bytes(bits), cluster)
    _write_clusters(f, cpos, up, upcase, cluster)

    boot = bytearray(BPS)
    boot[0:11] = b"\xeb\x76\x90EXFAT   "
    struct.pack_into("<QQIIIIIIHHBBBBB", boot, 64, offset // BPS, total, fo, fl, heap, count,
                     clus[""][0], 0x1234ABCD, 0x0100, 0, 9, spc.bit_length() - 1, 1, 0x80, 0)
    boot[510:512] = b"\x55\xaa"
    region = bytes(boot) + b"".join(bytes(510) + b"\x55\xaa" for _ in range(8)) + bytes(2 * BPS)
    chk = 0
    for i, b in enumerate(region):
        if i not in (106, 107, 112):
            chk = _rot(chk, b, 32)
    region += struct.pack("<I", chk) * (BPS // 4)
    f.seek(offset)
    f.write(region)
    f.seek(offset + fo * BPS)
    f.write(struct.pack(f"<{len(fat)}I", *fat).ljust(fl * BPS, b"\0"))
    f.seek(offset + size - 1)
    f.write(b"\0")
    return out
