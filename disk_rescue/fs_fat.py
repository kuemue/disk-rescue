"""FAT16, FAT32 and exFAT readers: folders, names, dates and cluster chains from the rescue copy.

Both readers re-parse lazily from read()/state_at on every call, so they see each new piece of the
copy, and they never raise on garbage: every number from the disk is range-checked before use.
"""
import calendar
import struct
import time

from .fs_common import Entry, gb, is_read, merge, not_tried

DIR_MAX = 256 << 20   # largest folder read; real FAT folders stop at 2 MiB, exFAT at 256 MiB


def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def _u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def _dos_tuple(d, t):
    """FAT date and time words -> local-time tuple, or None when the date is not a real one."""
    y, m, day = 1980 + (d >> 9), (d >> 5) & 15, d & 31
    hh, mm, ss = t >> 11, (t >> 5) & 63, (t & 31) * 2
    if not (1 <= m <= 12 and 1 <= day <= 31 and hh < 24 and mm < 60 and ss < 60):
        return None
    return (y, m, day, hh, mm, ss, 0, 0, -1)


def _lfn_sum(name11):
    s = 0
    for c in name11:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


class _Reader:
    kind = "FAT"
    fill = b"\xe5"   # unreadable folder bytes read as deleted entries: skipped, not "end of folder"

    def __init__(self, read, part_offset, state_at, *, number=1, part_size=0, fat_time=time.mktime):
        self.read, self.part_offset, self.state_at = read, part_offset, state_at
        self.number, self.part_size, self.fat_time = number, part_size, fat_time
        self._load()

    # -- shared machinery -------------------------------------------------------------
    def _load(self):
        self.ok, self.cluster, self._cache = False, 0, {}
        if is_read(self.state_at, self.part_offset, 512):
            try:
                self.ok = self._boot(self.read(self.part_offset, 512))
            except (struct.error, ValueError, ZeroDivisionError):
                self.ok = False
        self.label = f"Partition {self.number}, {self.kind}, {gb(self.part_size)}"
        return self.ok

    def _bad(self, pos, n):
        s = self.state_at(pos, n)
        return n - s.get('+', 0) - s.get('?', 0) > 0

    def _fat_ranges(self):
        """FAT 1, plus the FAT 2 sectors that stand in for bad FAT 1 sectors."""
        out = [(self.fat1, self.fat_len)]
        if self.fat2 is not None and self._bad(self.fat1, self.fat_len):
            out += [(self.fat2 + i, self.bps) for i in range(0, self.fat_len, self.bps)
                    if self._bad(self.fat1 + i, self.bps)]
        return out

    def _next(self, c):
        off = c * self.width
        i = off // self.bps
        if i not in self._cache:
            pos = self.fat1 + i * self.bps
            if self.fat2 is not None and self._bad(pos, self.bps):
                pos = self.fat2 + i * self.bps
            self._cache[i] = self.read(pos, self.bps)
        b = self._cache[i]
        o = off % self.bps
        return _u16(b, o) if self.width == 2 else _u32(b, o) & self.mask

    def _chain(self, first, need=None, seen=None):
        """Clusters from `first`. Returns (clusters, broken); broken = ended before `need` clusters."""
        out, mine = [], set()
        seen = mine if seen is None else seen
        c = first
        while True:
            if c < 2 or c > self.maxc or c in seen:
                return out, need is not None
            out.append(c)
            seen.add(c)
            if need is not None and len(out) >= need:
                return out, False
            c = self._next(c)
            if c >= self.eoc:
                return out, need is not None

    def _cpos(self, c):
        return self.data + (c - 2) * self.cluster

    def _extents(self, clusters, size):
        ext, fo = [], 0
        for c in clusters:
            n = min(self.cluster, size - fo)
            if n <= 0:
                break
            p = self._cpos(c)
            if ext and ext[-1][1] + ext[-1][2] == p:
                ext[-1] = (ext[-1][0], ext[-1][1], ext[-1][2] + n)
            else:
                ext.append((fo, p, n))
            fo += n
        return ext

    def _file(self, path, size, mtime, first, nofat, valid=None):
        if size == 0:
            return Entry(path, False, 0, mtime, [], valid=valid)
        need = -(-size // self.cluster)
        if nofat:
            ok = 2 <= first and first + need - 1 <= self.maxc
            clusters, broken = (range(first, first + need) if ok else []), not ok
        else:
            clusters, broken = self._chain(first, need)
        if broken:
            return Entry(path, False, size, mtime, None, valid=valid, note="broken chain")
        return Entry(path, False, size, mtime, self._extents(clusters, size), valid=valid)

    def _walk(self):
        """All entries, folder ranges and every folder range found so far (level by level)."""
        ents, dirs = [], []
        seen = set()
        level = [("", self._root(seen), None)]
        while level:
            nxt = []
            for path, ranges, ent in level:
                dirs += ranges
                parts, bad = [], False
                for p, n in ranges:
                    if is_read(self.state_at, p, n):
                        parts.append(self.read(p, n))
                    else:
                        parts.append(self.fill * n)
                        bad = True
                if bad and ent is not None:
                    ent.note = "folder unreadable"
                for name, is_dir, size, mtime, first, nofat, valid in self._parse_dir(b"".join(parts)):
                    p = f"{path}\\{name}" if path else name
                    if is_dir:
                        e = Entry(p, True, 0, mtime, [])
                        nxt.append((p, self._dir_ranges(first, size, nofat, seen), e))
                    else:
                        e = self._file(p, size, mtime, first, nofat, valid)
                    ents.append(e)
            level = nxt
        return ents, dirs

    def _dir_ranges(self, first, size, nofat, seen):
        cap = DIR_MAX // self.cluster          # a damaged folder entry must not ask for gigabytes
        if nofat:
            n = min(-(-size // self.cluster), cap) if self.cluster else 0
            if first < 2 or first + n - 1 > self.maxc:
                return []
            clusters = [c for c in range(first, first + n) if c not in seen]
            seen.update(clusters)
        else:
            clusters = self._chain(first, need=cap, seen=seen)[0]
        return [(self._cpos(c), self.cluster) for c in clusters]

    # -- public -----------------------------------------------------------------------
    def needs(self):
        if not self._load():
            return not_tried(self.state_at, [(self.part_offset, 512)])
        fat = not_tried(self.state_at, self._fat_ranges())
        if fat:
            return fat
        return not_tried(self.state_at, self._walk()[1])

    def meta_ranges(self):
        boot = [(self.part_offset, 512)]
        if not self._load():
            return boot
        fats = [(self.fat1, self.fat_len)] + ([(self.fat2, self.fat_len)] if self.fat2 is not None else [])
        return merge(boot + fats + self._walk()[1], align=1)

    def entries(self):
        return self._walk()[0] if self._load() else []


class FatReader(_Reader):
    """FAT16 and FAT32 (FAT32 when the 16-bit FAT size field is 0)."""

    def _boot(self, b):
        bps, spc, res, nf = _u16(b, 11), b[13], _u16(b, 14), b[16]
        rootent, tot = _u16(b, 17), _u16(b, 19) or _u32(b, 32)
        fat32 = _u16(b, 22) == 0
        fsz = _u32(b, 36) if fat32 else _u16(b, 22)
        if (b[510:512] != b"\x55\xaa" or bps not in (512, 1024, 2048, 4096)
                or spc not in (1, 2, 4, 8, 16, 32, 64, 128) or res < 1 or nf not in (1, 2)
                or fsz == 0 or (rootent == 0) != fat32):
            return False
        root_secs = -(-rootent * 32 // bps)
        data_sec = res + nf * fsz + root_secs
        count = (tot - data_sec) // spc
        self.width = 4 if fat32 else 2
        if count < 1 or (self.part_size and tot * bps > self.part_size):
            return False                       # a volume bigger than its partition is a lying boot sector
        self.kind = "FAT32" if fat32 else "FAT16"
        self.bps, self.cluster = bps, bps * spc
        self.mask, self.eoc = (0x0FFFFFFF, 0x0FFFFFF8) if fat32 else (0xFFFF, 0xFFF8)
        self.maxc = min(count + 1, fsz * bps // self.width - 1)
        self.fat1 = self.part_offset + res * bps
        self.fat_len = fsz * bps
        self.fat2 = self.fat1 + self.fat_len if nf == 2 else None
        self.root_pos = self.part_offset + (res + nf * fsz) * bps
        self.root_len = rootent * 32
        self.data = self.part_offset + data_sec * bps
        self.root_clus = _u32(b, 44) if fat32 else 0
        return True

    def _root(self, seen):
        if self.kind == "FAT16":
            return [(self.root_pos + i, min(self.bps, self.root_len - i)) for i in range(0, self.root_len, self.bps)]
        return self._dir_ranges(self.root_clus, 0, False, seen)

    def _parse_dir(self, buf):
        out, lfn, chk = [], {}, None
        for i in range(0, len(buf) - 31, 32):
            e = buf[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                lfn = {}
                continue
            if e[11] & 0x3F == 0x0F:
                if e[0] & 0x40:
                    lfn, chk = {}, e[13]
                if e[13] == chk:
                    lfn[e[0] & 0x1F] = e[1:11] + e[14:26] + e[28:32]
                continue
            if e[11] & 0x08 or e[0] == 0x2E:   # volume label, '.' and '..'
                lfn = {}
                continue
            name = ""
            if lfn and chk == _lfn_sum(e[:11]) and sorted(lfn) == list(range(1, len(lfn) + 1)):
                name = b"".join(lfn[k] for k in sorted(lfn)).decode("utf-16le", "replace").split("\0")[0]
            lfn = {}
            if not name:
                raw = (b"\xe5" + e[1:11]) if e[0] == 5 else e[:11]
                base, ext = raw[:8].decode("cp437").rstrip(" "), raw[8:].decode("cp437").rstrip(" ")
                base = base.lower() if e[12] & 0x08 else base
                ext = ext.lower() if e[12] & 0x10 else ext
                name = base + ("." + ext if ext else "")
            if not name.strip():
                continue
            first = _u16(e, 26) | (_u16(e, 20) << 16 if self.kind == "FAT32" else 0)
            t = _dos_tuple(_u16(e, 24), _u16(e, 22))
            mtime = self._time(t)
            out.append((name, bool(e[11] & 0x10), _u32(e, 28), mtime, first, False, None))
        return out

    def _time(self, t):
        try:
            return float(self.fat_time(t)) if t else None
        except (ValueError, OverflowError):
            return None


class ExfatReader(_Reader):
    kind = "exFAT"
    fill = b"\xff"   # unreadable folder bytes: in-use type that is no file entry, skipped

    def _boot(self, b):
        if b[3:11] != b"EXFAT   ":
            return False
        bs, cs = b[108], b[109]
        fo, fl, ho, cc, rc, nf = _u32(b, 80), _u32(b, 84), _u32(b, 88), _u32(b, 92), _u32(b, 96), b[110]
        vl = _u64(b, 72)
        if not (9 <= bs <= 12 and bs + cs <= 25 and nf in (1, 2) and fo >= 24 and fl > 0
                and ho >= fo + fl * nf and 2 <= rc <= cc + 1 and ho + (cc << cs) <= vl
                and not (self.part_size and vl << bs > self.part_size)):
            return False                       # cluster heap past the volume, or volume past the partition
        self.bps, self.cluster, self.width = 1 << bs, 1 << (bs + cs), 4
        self.mask, self.eoc = 0xFFFFFFFF, 0xFFFFFFF8
        self.maxc = min(cc + 1, fl * self.bps // 4 - 1)
        self.fat1 = self.part_offset + fo * self.bps
        self.fat_len = fl * self.bps
        self.fat2 = self.fat1 + self.fat_len if nf == 2 else None
        self.data = self.part_offset + ho * self.bps
        self.root_clus = rc
        return True

    def _root(self, seen):
        return self._dir_ranges(self.root_clus, 0, False, seen)

    def _parse_dir(self, buf):
        out, i = [], 0
        while i + 32 <= len(buf):
            if buf[i] == 0:
                break
            if buf[i] != 0x85:   # deleted (in-use bit clear), bitmap, upcase, label, others
                i += 32
                continue
            n = buf[i + 1]
            f, s = buf[i:i + 32], buf[i + 32:i + 32 + 32 * n]
            if n < 2 or len(s) < 32 * n or s[0] != 0xC0:
                i += 32
                continue
            names = [s[k + 2:k + 32] for k in range(32, 32 * n, 32) if s[k] == 0xC1]
            name = b"".join(names).decode("utf-16le", "replace")[:s[3]]
            if name.strip():
                out.append((name, bool(_u16(f, 4) & 0x10), _u64(s, 24), self._time(f),
                            _u32(s, 20), bool(s[1] & 2), _u64(s, 8)))
            i += 32 * (n + 1)
        return out

    def _time(self, f):
        ts, ms10, off = _u32(f, 12), f[21], f[23]
        t = _dos_tuple(ts >> 16, ts & 0xFFFF)
        if not t:
            return None
        extra = ms10 / 100 if ms10 < 200 else 0
        try:
            if off & 0x80:   # UTC offset valid: 7-bit signed, 15-minute steps
                o = off & 0x7F
                o = o - 128 if o >= 64 else o
                return calendar.timegm(t) - o * 900 + extra
            return float(self.fat_time(t)) + extra
        except (ValueError, OverflowError):
            return None
