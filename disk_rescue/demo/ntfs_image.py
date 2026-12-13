"""Write a small NTFS volume that our reader (fs_ntfs) understands. Not meant for Windows.

Layout: boot sector at cluster 0, the MFT (1024-byte records) from cluster 2, then folder index
blocks and file data. Records 0-23 are system records (only 0 and 5 are filled), user records
start at 24.
"""
import struct

REC = 1024
STRIDE = 512
FILETIME_1970 = 116444736000000000
RESIDENT_MAX = 600
ROOT_MAX_KIDS = 8


def _ft(t):
    return int(t * 1e7) + FILETIME_1970


def fixup(buf, usa_off, count, usn=b"\x01\x00"):
    """Write the update sequence: the last 2 bytes of each 512-byte stride go to the array."""
    for k in range(1, count):
        e = k * STRIDE - 2
        buf[usa_off + 2 * k:usa_off + 2 * k + 2] = buf[e:e + 2]
        buf[e:e + 2] = usn
    buf[usa_off:usa_off + 2] = usn


def _pad8(b):
    return b + bytes(-len(b) % 8)


def _resident(t, value, name="", aid=0):
    nm = name.encode("utf-16-le")
    head_len = 0x18 + len(nm)
    vo = head_len + (-head_len % 8)
    body = bytearray(vo)
    body[0x18:0x18 + len(nm)] = nm
    body += value
    body = _pad8(bytes(body))
    hdr = struct.pack("<IIBBHHHIHBB", t, len(body), 0, len(nm) // 2, 0x18, 0, aid, len(value), vo, 0, 0)
    return hdr + body[0x18:]


def runlist(runs):
    """runs = [(lcn, n)] -> NTFS mapping pairs (lcn as delta from the last one)."""
    out, prev = bytearray(), 0
    for lcn, n in runs:
        ln = n.to_bytes(8, "little").rstrip(b"\0") or b"\0"
        d = lcn - prev
        nb = 1
        while not -(1 << (8 * nb - 1)) <= d < (1 << (8 * nb - 1)):
            nb += 1
        out += bytes([len(ln) | (nb << 4)]) + ln + d.to_bytes(nb, "little", signed=True)
        prev = lcn
    return bytes(out) + b"\0"


def _nonresident(t, runs, cluster, real, svcn=0, name="", flags=0, aid=0):
    nm = name.encode("utf-16-le")
    ro = 0x40 + len(nm)
    ro += -ro % 8
    n_cl = sum(n for _, n in runs)
    body = bytearray(ro)
    body[0x40:0x40 + len(nm)] = nm
    body += runlist(runs)
    body = _pad8(bytes(body))
    alloc = n_cl * cluster if svcn == 0 else 0
    hdr = struct.pack("<IIBBHHHQQHHIQQQ", t, len(body), 1, len(nm) // 2, 0x40, flags, aid,
                      svcn, svcn + n_cl - 1, ro, 0, 0, alloc, real if svcn == 0 else 0,
                      real if svcn == 0 else 0)
    return hdr + body[0x40:]


def _std_info(mtime):
    t = _ft(mtime)
    return struct.pack("<QQQQI", t, t, t, t, 0x20) + bytes(12)


def _file_name(parent, name, mtime, size=0, is_dir=False):
    nm = name.encode("utf-16-le")
    t = _ft(mtime)
    return struct.pack("<QQQQQQQIIBB", parent | (1 << 48), t, t, t, t, size, size,
                       0x10000000 if is_dir else 0x20, 0, len(nm) // 2, 1) + nm


def _index_entry(ref, key):
    body = struct.pack("<QHHI", ref | (1 << 48), 0, len(key), 0) + key
    body = bytearray(_pad8(body))
    body[8:10] = struct.pack("<H", len(body))
    return bytes(body)


def _end_entry(vcn=None):
    if vcn is None:
        return struct.pack("<QHHI", 0, 16, 0, 2)
    return struct.pack("<QHHIQ", 0, 24, 0, 3, vcn)


def _record(no, attrs, flags=1, base=0):
    buf = bytearray(REC)
    count = REC // STRIDE + 1
    struct.pack_into("<4sHHQHHHHIIQHHI", buf, 0, b"FILE", 0x30, count, 0, 1, 1, 0x38, flags,
                     0, REC, base | (1 << 48) if base else 0, len(attrs), 0, no)
    off = 0x38
    for a in attrs:
        buf[off:off + len(a)] = a
        off += len(a)
    buf[off:off + 8] = struct.pack("<II", 0xFFFFFFFF, 0)
    assert off + 8 <= REC - 2, f"record {no} too full"
    struct.pack_into("<I", buf, 0x18, off + 8)
    fixup(buf, 0x30, count)
    return bytes(buf)


def _index_root(entries, block, ia_vcn=None):
    nodes = b"".join(entries) + _end_entry(ia_vcn)
    head = struct.pack("<IIIB3s", 0x30, 1, block, 1, b"")
    node = struct.pack("<IIIB3s", 16, 16 + len(nodes), 16 + len(nodes), 1 if ia_vcn is not None else 0, b"")
    return head + node + nodes


def _indx_block(entries, vcn, block):
    buf = bytearray(block)
    count = block // STRIDE + 1
    nodes = b"".join(entries) + _end_entry()
    eo = 0x40 - 0x18
    struct.pack_into("<4sHHQQIIIB", buf, 0, b"INDX", 0x28, count, 0, vcn, eo, eo + len(nodes), block - 0x18, 0)
    buf[0x40:0x40 + len(nodes)] = nodes
    fixup(buf, 0x28, count)
    return bytes(buf)


def make_ntfs(f, offset, size, tree, cluster=4096, mtime=1577934246.0, fragment=(),
              mft_fragmented=False, extension=()):
    """Write the volume at byte `offset` of open file f. tree = {"Folder\\name.jpg": bytes}.
    Paths in `fragment` get 2 non-adjacent runs. Paths in `extension` keep their second run in an
    extension record, numbered base record + 1.
    Returns {file path: (record_no, [(file_offset, disk_pos, length)])}; resident files have []."""
    cl = cluster
    folders, kids = {"": 5}, {"": []}
    recs, nxt = {}, 24
    for p in sorted(tree):
        parts = p.split("\\")
        for i in range(1, len(parts)):
            d = "\\".join(parts[:i])
            if d not in folders:
                folders[d], kids[d], nxt = nxt, [], nxt + 1
                kids["\\".join(parts[:i - 1])].append(d)
        recs[p], nxt = nxt, nxt + 1
        kids["\\".join(parts[:-1])].append(p)
        if p in extension:
            nxt += 1
    n_rec = nxt
    mft_cl = -(-n_rec * REC // cl)
    nxt_lcn = 2
    if mft_fragmented:
        a = mft_cl // 2 or 1
        mft_runs = [(2, a), (2 + a + 3, mft_cl - a)]
        nxt_lcn = 2 + mft_cl + 3
    else:
        mft_runs = [(2, mft_cl)]
        nxt_lcn = 2 + mft_cl

    def alloc(n):
        nonlocal nxt_lcn
        lcn, nxt_lcn = nxt_lcn, nxt_lcn + n
        assert nxt_lcn * cl <= size, "volume too small"
        return lcn

    def put(lcn, data):
        f.seek(offset + lcn * cl)
        f.write(data)

    out = {}
    records = {}
    for p, data in tree.items():
        rec = recs[p]
        parent, name = p.rpartition("\\")[0], p.rpartition("\\")[2]
        attrs = [_resident(0x10, _std_info(mtime)),
                 _resident(0x30, _file_name(folders[parent], name, mtime, len(data)), aid=1)]
        if len(data) <= RESIDENT_MAX:
            attrs.append(_resident(0x80, data, aid=2))
            out[p] = (rec, [])
        else:
            n = -(-len(data) // cl)
            if p in fragment or p in extension:
                assert n >= 2, f"{p} needs 2+ clusters to split"
                h = n // 2
                runs = [(alloc(h), h)]
                alloc(1)                                  # the gap that makes the runs non-adjacent
                runs.append((alloc(n - h), n - h))
            else:
                runs = [(alloc(n), n)]
            ext, fo = [], 0
            for lcn, k in runs:
                put(lcn, data[fo:fo + k * cl])
                ext.append((fo, offset + lcn * cl, min(k * cl, len(data) - fo)))
                fo += k * cl
            out[p] = (rec, ext)
            if p in extension:
                attrs.append(_nonresident(0x80, runs[:1], cl, len(data), aid=2))
                h = runs[0][1]
                tail = _nonresident(0x80, runs[1:], cl, len(data), svcn=h)
                records[rec + 1] = _record(rec + 1, [tail], base=rec)
            else:
                attrs.append(_nonresident(0x80, runs, cl, len(data), aid=2))
        records[rec] = _record(rec, attrs)

    for d, rec in folders.items():
        entries = []
        for k in kids[d]:
            ref = folders[k] if k in folders else recs[k]
            nm = k.rpartition("\\")[2]
            key = _file_name(rec, nm, mtime, len(tree.get(k, b"")), k in folders)
            entries.append(_index_entry(ref, key))
        name = d.rpartition("\\")[2] if d else "."
        attrs = [_resident(0x10, _std_info(mtime)),
                 _resident(0x30, _file_name(folders[d.rpartition("\\")[0]] if d else 5, name, mtime,
                                            is_dir=True), aid=1)]
        small = _resident(0x90, _index_root(entries, cl), "$I30", aid=2)
        if len(entries) <= ROOT_MAX_KIDS and 0x38 + sum(map(len, attrs)) + len(small) + 8 <= REC - 2:
            attrs.append(small)
        else:
            blocks, cur = [], []
            for e in entries:
                if 0x40 + sum(map(len, cur)) + len(e) + 16 > cl:
                    blocks.append(cur)
                    cur = []
                cur.append(e)
            blocks.append(cur)
            lcn = alloc(len(blocks))
            for i, b in enumerate(blocks):
                put(lcn + i, _indx_block(b, i, cl))
            attrs.append(_resident(0x90, _index_root([], cl, ia_vcn=0), "$I30", aid=2))
            attrs.append(_nonresident(0xA0, [(lcn, len(blocks))], cl, len(blocks) * cl, name="$I30", aid=3))
        records[rec] = _record(rec, attrs, flags=3)

    mft_bytes = mft_cl * cl
    records[0] = _record(0, [_resident(0x10, _std_info(mtime)),
                             _resident(0x30, _file_name(5, "$MFT", mtime), aid=1),
                             _nonresident(0x80, mft_runs, cl, mft_bytes, aid=2)])
    mft = bytearray(mft_bytes)
    for no, r in records.items():
        mft[no * REC:(no + 1) * REC] = r
    fo = 0
    for lcn, k in mft_runs:
        put(lcn, mft[fo:fo + k * cl])
        fo += k * cl

    spc = cl // 512
    boot = bytearray(512)
    struct.pack_into("<3s8sHB", boot, 0, b"\xebR\x90", b"NTFS    ", 512, spc)
    struct.pack_into("<B", boot, 0x15, 0xF8)
    struct.pack_into("<QQQb", boot, 0x28, size // 512 - 1, 2, 0, -10)   # -10: 2^10-byte records
    struct.pack_into("<b", boot, 0x44, 1)
    boot[510:512] = b"\x55\xaa"
    f.seek(offset)
    f.write(boot)
    f.seek(0, 2)                                    # make the image cover the whole volume
    if f.tell() < offset + size:
        f.seek(offset + size - 1)
        f.write(b"\0")
    return out
