"""NTFS reader: reads the file table (MFT) from the rescue copy and lists every file with its disk
areas. Folder indexes ($I30) give names for files whose own MFT record is unreadable.
Works only through read(pos, n) and state_at(pos, n) (see fs_common); never writes anything."""
import struct
from collections import defaultdict

from .fs_common import Entry, gb, is_read, merge, not_tried

STRIDE = 512                    # NTFS update sequence stride
CHUNK = 4 << 20
FILETIME_1970 = 116444736000000000
MASK48 = 0xFFFFFFFFFFFF
ROOT = 5
FIRST_USER = 24
LOST = "Lost and found"
NAME_ONLY = "name only (record unreadable)"
MAX_VOLUME = 1 << 50                 # 1 PiB: no real volume is bigger


def fixup(r):
    """Undo the update sequence; None when a stride is torn (half-written or damaged)."""
    uo, uc = struct.unpack("<HH", r[4:8])
    if uc < 1 or uo + 2 * uc > len(r) or (uc - 1) * STRIDE > len(r):
        return None
    usn = r[uo:uo + 2]
    r = bytearray(r)
    for k in range(1, uc):
        e = k * STRIDE - 2
        if r[e:e + 2] != usn:
            return None
        r[e:e + 2] = r[uo + 2 * k:uo + 2 * k + 2]
    return bytes(r)


def runlist(b):
    """NTFS mapping pairs -> [(lcn or None for sparse, clusters)]."""
    i, lcn, out = 0, 0, []
    while i < len(b) and b[i]:
        h = b[i]
        ls, os_ = h & 15, h >> 4
        if not ls or ls > 8 or os_ > 8:
            break
        i += 1
        ln = int.from_bytes(b[i:i + ls], "little")
        i += ls
        if os_:
            lcn += int.from_bytes(b[i:i + os_], "little", signed=True)
            i += os_
            out.append((lcn, ln))
        else:
            out.append((None, ln))
    return out


def attrs(r):
    off = struct.unpack("<H", r[0x14:0x16])[0]
    while off + 8 <= len(r):
        t, ln = struct.unpack("<II", r[off:off + 8])
        if t == 0xFFFFFFFF or ln < 0x18 or off + ln > len(r):
            return
        yield t, r[off:off + ln]
        off += ln


def _value(a):
    vl, vo = struct.unpack("<IH", a[0x10:0x16])
    return a[vo:vo + vl]


def _runs_of(a):
    return runlist(a[struct.unpack("<H", a[0x20:0x22])[0]:])


def index_entries(buf, start, end):
    """$I30 entries in [start, end): [(record, name, namespace, size, is_dir)]."""
    out, o = [], start
    while o + 16 <= end:
        ref, el, kl, fl = struct.unpack("<QHHI", buf[o:o + 16])
        if el < 16 or o + el > len(buf):
            break
        if kl >= 0x42 and not fl & 2:
            k = buf[o + 16:o + 16 + kl]
            nl, ns = k[0x40], k[0x41]
            out.append((ref & MASK48, k[0x42:0x42 + 2 * nl].decode("utf-16-le", "replace"), ns,
                        struct.unpack("<Q", k[0x30:0x38])[0],
                        bool(struct.unpack("<I", k[0x38:0x3C])[0] & 0x10000000)))
        if fl & 2:
            break
        o += el
    return out


class _Table:
    """What one pass over the MFT found."""
    def __init__(self):
        self.names = {}                  # rec -> (parent, name)
        self.dirs = set()
        self.data = defaultdict(list)    # base rec -> [(start_vcn, runs)]
        self.size, self.valid, self.flags, self.resident, self.mtime = {}, {}, {}, {}, {}
        self.bad = set()                 # records not fully read, or torn
        self.index = defaultdict(list)   # folder rec -> $I30 entries from INDEX_ROOT
        self.ia = defaultdict(list)      # folder rec -> $INDEX_ALLOCATION runs
        self.block = {}                  # folder rec -> index block size


class NtfsReader:
    def __init__(self, read, part_offset, state_at, *, number=1, part_size=0):
        self.read, self.part, self.state_at = read, part_offset, state_at
        self.part_size = part_size
        self.label = f"Partition {number}, NTFS, {gb(part_size)}"

    # --- boot sector and MFT layout, parsed fresh each time ---
    def _geometry(self):
        bs = self.read(self.part, 512)
        if len(bs) < 512 or bs[3:11] != b"NTFS    ":
            return None
        bps, spc = struct.unpack("<HB", bs[11:14])
        if bps not in (512, 1024, 2048, 4096) or not spc:
            return None
        cl = bps * spc if spc <= 0x80 else bps << (256 - spc)
        mft_lcn = struct.unpack("<Q", bs[0x30:0x38])[0]
        c = struct.unpack("<b", bs[0x40:0x41])[0]
        rs = c * cl if c > 0 else 1 << -c
        if not 512 <= rs <= 65536 or cl > 2 << 20:
            return None
        return cl, rs, mft_lcn

    @property
    def ok(self):
        return self._geometry() is not None

    @property
    def cluster(self):
        g = self._geometry()
        return g[0] if g else 0

    def _rec0_pos(self, g):
        cl, rs, mft_lcn = g
        return self.part + mft_lcn * cl, rs

    def _mft_runs(self, g):
        pos, rs = self._rec0_pos(g)
        if not is_read(self.state_at, pos, rs):
            return []
        raw = self.read(pos, rs)
        r = fixup(raw) if raw[:4] == b"FILE" else None
        if not r:
            return []
        segs = []
        for t, a in attrs(r):
            if t == 0x80 and a[8] and a[9] == 0:
                segs.append((struct.unpack("<Q", a[0x10:0x18])[0], _runs_of(a)))
        cl = g[0]
        end = self.part_size or MAX_VOLUME          # runs off the partition come from a lying record 0
        out, total = [], 0
        for _, runs in sorted(segs, key=lambda s: s[0]):
            for l, n in runs:
                if l is None or l < 0 or n <= 0 or (l + n) * cl > end:
                    continue
                total += n * cl
                if total > end:                       # an MFT bigger than its partition is garbage
                    return out
                out.append((l, n))
        return out

    def _scan(self, g, runs):
        cl, rs, _ = g
        tb = _Table()
        recno = 0
        # shortcut: a record that straddles two MFT runs (cluster < record) is read wrongly;
        # upgrade if a disk with 512-byte clusters shows up.
        for lcn, n in runs:
            pos = self.part + lcn * cl
            for off in range(0, n * cl, CHUNK):
                ln = min(CHUNK, n * cl - off)
                chunk = self.read(pos + off, ln)
                for k in range(0, ln - rs + 1, rs):
                    rec, recno = recno, recno + 1
                    if not is_read(self.state_at, pos + off + k, rs):
                        tb.bad.add(rec)
                        continue
                    raw = chunk[k:k + rs]
                    if raw[:4] != b"FILE":
                        continue
                    try:
                        r = fixup(raw)
                        if r is None:
                            tb.bad.add(rec)
                        else:
                            self._parse(rec, r, tb)
                    except (struct.error, IndexError, ValueError):
                        tb.bad.add(rec)
        return tb

    @staticmethod
    def _parse(rec, r, tb):
        fl = struct.unpack("<H", r[0x16:0x18])[0]
        if not fl & 1:
            return                                   # free record
        base = struct.unpack("<Q", r[0x20:0x28])[0] & MASK48
        owner = base or rec
        if not base and fl & 2:
            tb.dirs.add(rec)
        for t, a in attrs(r):
            nonres, unnamed = a[8], a[9] == 0
            if t == 0x10 and not nonres:
                ft = struct.unpack("<Q", _value(a)[8:16])[0]
                tb.mtime[owner] = (ft - FILETIME_1970) / 1e7
            elif t == 0x30 and not nonres:
                v = _value(a)
                nl, ns = v[0x40], v[0x41]
                if ns != 2 or owner not in tb.names:     # prefer the long name over the DOS 8.3 one
                    tb.names[owner] = (struct.unpack("<Q", v[0:8])[0] & MASK48,
                                       v[0x42:0x42 + 2 * nl].decode("utf-16-le", "replace"))
            elif t == 0x80 and unnamed:
                if not nonres:
                    v = _value(a)
                    tb.size[owner] = tb.valid[owner] = len(v)
                    tb.resident[owner] = bytes(v)
                else:
                    svcn = struct.unpack("<Q", a[0x10:0x18])[0]
                    af = struct.unpack("<H", a[0x0C:0x0E])[0]
                    if svcn == 0:
                        tb.size[owner], tb.valid[owner] = struct.unpack("<QQ", a[0x30:0x40])
                    if af & 1:
                        tb.flags[owner] = "compressed"
                    if af & 0x4000:
                        tb.flags[owner] = "encrypted"
                    tb.data[owner].append((svcn, _runs_of(a)))
            elif t == 0x90 and not nonres:
                v = _value(a)
                tb.block[owner] = struct.unpack("<I", v[8:12])[0]
                eo, eu = struct.unpack("<II", v[16:24])
                tb.index[owner] += index_entries(v, 16 + eo, min(16 + eu, len(v)))
            elif t == 0xA0 and nonres:
                tb.ia[owner] += _runs_of(a)

    def _ia_ranges(self, tb, cl):
        return [(self.part + l * cl, n * cl) for d in tb.ia for l, n in tb.ia[d] if l is not None]

    def _indx_entries(self, tb, d, cl):
        blk = tb.block.get(d, 4096)
        if blk < 512 or blk > 65536 or blk % 512:
            blk = 4096
        out = []
        for lcn, n in tb.ia.get(d, []):
            if lcn is None or (self.part_size and (lcn + n) * cl > self.part_size):
                continue                             # a run off the partition is garbage
            for b in range(n * cl // blk):
                q = self.part + lcn * cl + b * blk
                if not is_read(self.state_at, q, blk):
                    continue
                raw = self.read(q, blk)
                r = fixup(raw) if raw[:4] == b"INDX" else None
                if r:
                    eo, eu = struct.unpack("<II", r[0x18:0x20])
                    out += index_entries(r, 0x18 + eo, min(0x18 + eu, len(r)))
        return out

    # --- the public calls ---
    def needs(self):
        """The ranges still not tried that this reader wants next (boot, record 0, MFT, indexes)."""
        try:
            nt = lambda rs: not_tried(self.state_at, rs)
            if not is_read(self.state_at, self.part, 512):
                return nt([(self.part, 512)])
            g = self._geometry()
            if g is None:
                return []
            t = nt([self._rec0_pos(g)])
            if t:
                return t
            runs = self._mft_runs(g)
            if not runs:
                return []
            t = nt([(self.part + l * g[0], n * g[0]) for l, n in runs])
            if t:
                return t
            tb = self._scan(g, runs)
            return nt(self._ia_ranges(tb, g[0])) if tb.bad else []
        except Exception:                            # garbage on a failing disk must never stop the copy
            return []

    def meta_ranges(self):
        out = [(self.part, 512)]
        g = self._geometry()
        if g:
            out.append(self._rec0_pos(g))
            runs = self._mft_runs(g)
            out += [(self.part + l * g[0], n * g[0]) for l, n in runs]
            if runs:
                out += self._ia_ranges(self._scan(g, runs), g[0])
        return merge(out)

    def entries(self):
        g = self._geometry()
        if g is None:
            return []
        cl = g[0]
        runs = self._mft_runs(g)
        if not runs:
            return []
        tb = self._scan(g, runs)

        named = dict(tb.names)
        extra = {}                                   # unreadable rec -> (size, is_dir), named by an index
        if tb.bad:
            for d in tb.dirs:
                for kr, nm, ns, sz, isdir in tb.index.get(d, []) + self._indx_entries(tb, d, cl):
                    if ns != 2 and kr in tb.bad and kr not in named:
                        named[kr] = (d, nm)
                        extra[kr] = (sz, isdir)

        def path(rec):
            parts, seen, cur = [], set(), rec
            while cur != ROOT:
                v = named.get(cur)
                if v is None or cur in seen:
                    parts += [f"record {cur}", LOST]
                    break
                seen.add(cur)
                parts.append(v[1])
                cur = v[0]
            return "\\".join(reversed(parts))

        out = []
        for rec in sorted(named):
            if rec < FIRST_USER:
                continue
            p = path(rec)
            top = p.split("\\", 1)[0]
            if top.startswith("$") or top == "System Volume Information":
                continue
            if rec in extra:
                sz, isdir = extra[rec]
                out.append(Entry(p, isdir, 0 if isdir else sz, None, None, note=NAME_ONLY))
            elif rec in tb.dirs:
                out.append(Entry(p, True, 0, tb.mtime.get(rec), []))
            else:
                out.append(self._file(tb, rec, p, cl))
        return out

    def _file(self, tb, rec, p, cl):
        sz, mt, note = tb.size.get(rec, 0), tb.mtime.get(rec), tb.flags.get(rec, "")
        if rec in tb.resident:
            return Entry(p, False, sz, mt, [], resident=tb.resident[rec], valid=sz, note=note)
        segs = sorted(tb.data.get(rec, []), key=lambda s: s[0])
        vcn = 0
        for svcn, runs in segs:                      # segments must follow on with no gap
            if svcn != vcn:
                break
            vcn += sum(n for _, n in runs)
        if vcn * cl < sz:
            return Entry(p, False, sz, mt, None, valid=tb.valid.get(rec), note="file table damaged")
        ext, fo, left = [], 0, sz
        for _, runs in segs:
            for lcn, n in runs:
                take = min(n * cl, left)
                if take <= 0:
                    break
                if lcn is not None:                  # sparse runs are holes: no extent
                    ext.append((fo, self.part + lcn * cl, take))
                fo += take
                left -= take
        return Entry(p, False, sz, mt, ext, valid=tb.valid.get(rec, sz), note=note)
