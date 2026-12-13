"""Find lost photos and videos in a rescue copy by their file signatures."""
import hashlib
import os
import re
import struct

BUF = 1024 * 1024
OVERLAP = 64
MIN_SIZE = 20 * 1024
MAX_SIZE = 4 * 1024 ** 3
CHUNK = 4 * 1024 * 1024

PNG_SIG = b"\x89PNG\r\n\x1a\n"
JPEG_SIG = b"\xff\xd8\xff"
BRANDS = {
    b"isom": "mp4", b"iso2": "mp4", b"mp41": "mp4", b"mp42": "mp4",
    b"avc1": "mp4", b"M4V ": "mp4", b"qt  ": "mov",
    b"heic": "heic", b"heix": "heic", b"mif1": "heic",
}
EXT = {"jpeg": "jpg", "png": "png", "mp4": "mp4", "mov": "mov", "heic": "heic"}
_EOI_SCAN = re.compile(rb"\xff+[\x01-\xcf\xd8-\xfe]")
_DATE = re.compile(rb"^\s*(\d{4}):(\d{2}):(\d{2})")


def _merge(ranges):
    out = []
    for p, n in sorted((p, n) for p, n in ranges if n > 0):
        if out and p <= out[-1][0] + out[-1][1]:
            end = max(out[-1][0] + out[-1][1], p + n)
            out[-1] = (out[-1][0], end - out[-1][0])
        else:
            out.append((p, n))
    return out


def _subtract(areas, owned):
    owned = _merge(owned)
    out = []
    for p, n in _merge(areas):
        cur, end = p, p + n
        for op, on in owned:
            oe = op + on
            if oe <= cur or op >= end:
                continue
            if op > cur:
                out.append((cur, op - cur))
            cur = max(cur, oe)
            if cur >= end:
                break
        if cur < end:
            out.append((cur, end - cur))
    return out


# ---- EXIF ----

def _exif_date(tiff):
    """Return (year, month, day) from a TIFF block, or None."""
    try:
        if tiff[:2] == b"II":
            bo = "<"
        elif tiff[:2] == b"MM":
            bo = ">"
        else:
            return None
        if struct.unpack(bo + "H", tiff[2:4])[0] != 42:
            return None

        def ifd(off):
            n = struct.unpack(bo + "H", tiff[off:off + 2])[0]
            res = {}
            for i in range(min(n, 500)):
                e = off + 2 + i * 12
                tag, typ, cnt = struct.unpack(bo + "HHI", tiff[e:e + 8])
                if typ == 2:
                    vo = e + 8 if cnt <= 4 else struct.unpack(bo + "I", tiff[e + 8:e + 12])[0]
                    res[tag] = tiff[vo:vo + cnt]
                elif typ == 4 and cnt == 1:
                    res[tag] = struct.unpack(bo + "I", tiff[e + 8:e + 12])[0]
            return res

        d0 = ifd(struct.unpack(bo + "I", tiff[4:8])[0])
        cands = []
        sub = d0.get(0x8769)
        if isinstance(sub, int):
            try:
                cands.append(ifd(sub).get(0x9003))
            except struct.error:
                pass
        cands.append(d0.get(0x0132))
        for c in cands:
            if isinstance(c, bytes):
                m = _DATE.match(c)
                if m:
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    if 1970 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
                        return y, mo, d
    except (struct.error, IndexError):
        return None
    return None


# ---- end finders: each returns an end position (exclusive) or None ----

def _jpeg_end(read, start, limit):
    pos = start + 2
    exif = None
    for _ in range(300):
        h = read(pos, 4)
        if len(h) < 2 or h[0] != 0xFF or h[1] in (0x00, 0xFF) or h[1] < 0xC0 and h[1] != 0x01:
            return None, None
        m = h[1]
        if m == 0xD9 or m == 0xD8:
            return None, None
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            pos += 2
            continue
        if len(h) < 4:
            return None, None
        ln = struct.unpack(">H", h[2:4])[0]
        if ln < 2 or pos + 2 + ln > limit:
            return None, None
        if m == 0xE1 and exif is None:
            seg = read(pos + 4, ln - 2)
            if seg[:6] == b"Exif\0\0":
                exif = seg[6:]
        pos += 2 + ln
        if m == 0xDA:
            break
    else:
        return None, None
    top = min(limit, start + MAX_SIZE)
    while pos < top:
        data = read(pos, min(BUF, top - pos))
        if not data:
            return None, None
        for mt in _EOI_SCAN.finditer(data):
            if data[mt.end() - 1] == 0xD9:
                return pos + mt.end(), exif
        pos += len(data)
        if data[-1] == 0xFF and len(data) > 1:
            pos -= 1
    return None, None


def _png_end(read, start, limit):
    pos = start + 8
    first = True
    while pos + 12 <= limit and pos - start <= MAX_SIZE:
        h = read(pos, 8)
        if len(h) < 8:
            return None
        ln, typ = struct.unpack(">I4s", h)
        if not all(65 <= c <= 90 or 97 <= c <= 122 for c in typ):
            return None
        if first and (typ != b"IHDR" or ln != 13):
            return None
        first = False
        pos += 12 + ln
        if pos > limit:
            return None
        if typ == b"IEND":
            return pos
    return None


def _bmff_end(read, start, limit):
    pos = start
    end = None
    while pos + 8 <= limit and pos - start <= MAX_SIZE:
        h = read(pos, 16)
        if len(h) < 8:
            break
        size, typ = struct.unpack(">I4s", h[:8])
        hdr = 8
        if size == 1:
            if len(h) < 16:
                break
            size = struct.unpack(">Q", h[8:16])[0]
            hdr = 16
        if size == 0 or size < hdr or not all(0x20 <= c <= 0x7E for c in typ):
            break
        if pos + size > limit or pos + size - start > MAX_SIZE:
            break
        pos += size
        end = pos
    return end


# ---- main ----

def find_photos(read, state_at, read_areas, owned, out_dir, known, stop, progress):
    counts = {"jpeg": 0, "png": 0, "mp4": 0, "mov": 0, "heic": 0,
              "years": {}, "no_date": 0, "skipped_small": 0, "skipped_known": 0}
    areas = _subtract(read_areas, owned)
    total = sum(n for _, n in areas)
    seen = set()
    seq = {}

    def hash_file(start, size):
        h = hashlib.sha256()
        pos = start
        while pos < start + size:
            d = read(pos, min(CHUNK, start + size - pos))
            if not d:
                return None
            h.update(d)
            pos += len(d)
        return h.hexdigest()

    def next_name(folder, stem_prefix, key, ext, first_n):
        n = seq.get(key, first_n - 1) + 1
        while os.path.exists(os.path.join(folder, "%s%d.%s" % (stem_prefix, n, ext))):
            n += 1
        seq[key] = n
        return os.path.join(folder, "%s%d.%s" % (stem_prefix, n, ext))

    def save(kind, start, size, date):
        ext = EXT[kind]
        if date:
            y, mo, d = date
            folder = os.path.join(out_dir, str(y))
            prefix = "%04d-%02d-%02d_" % date
            key = prefix
        else:
            folder = os.path.join(out_dir, "No date")
            prefix = "found_"
            key = "nodate"
        os.makedirs(folder, exist_ok=True)
        dest = next_name(folder, prefix, key, ext, 1)
        part = dest + ".part"
        with open(part, "wb") as f:
            pos = start
            while pos < start + size:
                d = read(pos, min(CHUNK, start + size - pos))
                f.write(d)
                pos += len(d)
        os.replace(part, dest)
        counts[kind] += 1
        if date:
            counts["years"][date[0]] = counts["years"].get(date[0], 0) + 1
        else:
            counts["no_date"] += 1

    def handle(kind, start, limit):
        """Return the file end if a file was found (saved or skipped), else None."""
        date = None
        if kind == "jpeg":
            end, exif = _jpeg_end(read, start, limit)
            if end is not None and exif:
                date = _exif_date(exif)
        elif kind == "png":
            end = _png_end(read, start, limit)
        else:
            end = _bmff_end(read, start, limit)
        if end is None:
            return None
        size = end - start
        if size < MIN_SIZE:
            counts["skipped_small"] += 1
            return end
        if state_at(start, size).get("+", 0) != size:
            return end
        digest = hash_file(start, size)
        if digest is None:
            return end
        if (size, digest) in known or (size, digest) in seen:
            counts["skipped_known"] += 1
            return end
        seen.add((size, digest))
        save(kind, start, size, date)
        return end

    for a, n in areas:
        e = a + n
        cursor = a
        resume = a
        while cursor < e:
            if stop.is_set():
                return counts
            data = read(cursor, min(BUF + OVERLAP, e - cursor))
            if not data:
                break
            accept = min(BUF, e - cursor)
            cands = []
            for sig, kind in ((JPEG_SIG, "jpeg"), (PNG_SIG, "png")):
                i = data.find(sig)
                while i != -1:
                    cands.append((i, kind))
                    i = data.find(sig, i + 1)
            i = data.find(b"ftyp")
            while i != -1:
                if i >= 4 and i + 8 <= len(data):
                    k = BRANDS.get(data[i + 4:i + 8])
                    if k:
                        cands.append((i - 4, k))
                i = data.find(b"ftyp", i + 1)
            cands.sort()
            for off, kind in cands:
                if off >= accept:
                    break
                pos = cursor + off
                if pos < resume:
                    continue
                end = handle(kind, pos, e)
                if end is not None:
                    resume = end
            cursor = max(cursor + accept, resume)
            progress(min(total, _done(areas, a, min(cursor, e))), total)
    progress(total, total)
    return counts


def _done(areas, area_start, pos):
    d = 0
    for p, n in areas:
        if p == area_start:
            return d + (pos - p)
        d += n
    return d
