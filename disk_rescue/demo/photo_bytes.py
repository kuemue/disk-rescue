"""Make small, structurally valid photo and video files for tests and demos."""
import random
import struct
import zlib


def _jpeg(size, exif_date, seed):
    rng = random.Random(seed)
    head = b"\xff\xd8"
    if exif_date:
        date = exif_date.encode("ascii") + b"\0"
        # TIFF: header, IFD0 (1 entry: ExifIFD pointer), ExifIFD (1 entry: DateTimeOriginal)
        tiff = b"II*\0" + struct.pack("<I", 8)
        tiff += struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
        tiff += struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(date), 44) + struct.pack("<I", 0)
        tiff += date
        body = b"Exif\0\0" + tiff
        head += b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body
    head += b"\xff\xdb" + struct.pack(">H", 67) + b"\x00" + bytes(range(1, 65))
    head += b"\xff\xc0" + struct.pack(">H", 11) + b"\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    head += b"\xff\xc4" + struct.pack(">H", 20) + b"\x00" + bytes([1] + [0] * 15) + b"\x00"
    head += b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x01\x00\x00\x3f\x00"
    n = size - len(head) - 2
    if n < 0:
        raise ValueError("size too small for jpeg")
    out = bytearray()
    while len(out) < n:
        left = n - len(out)
        if rng.random() < 0.0005 and left >= 2:
            out += bytes([0xFF, 0xD0 + rng.randrange(8)])
            continue
        b = rng.randrange(256)
        if b == 0xFF:
            if left >= 2:
                out += b"\xff\x00"
            else:
                out.append(rng.randrange(255))
        else:
            out.append(b)
    return head + bytes(out) + b"\xff\xd9"


def _chunk(kind, data):
    c = kind + data
    return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)


def _png(size, seed):
    rng = random.Random(seed)
    out = b"\x89PNG\r\n\x1a\n"
    out += _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    remaining = size - len(out) - 12
    if remaining < 12:
        raise ValueError("size too small for png")
    while remaining > 0:
        data = min(remaining - 12, 65536)
        if remaining - (data + 12) != 0 and remaining - (data + 12) < 12:
            data = remaining - 24
        out += _chunk(b"IDAT", rng.randbytes(data))
        remaining -= data + 12
    return out + _chunk(b"IEND", b"")


def _bmff(size, brand, seed):
    rng = random.Random(seed)
    ftyp = struct.pack(">I", 24) + b"ftyp" + brand + b"\0\0\0\0" + brand + b"isom"
    free = struct.pack(">I", 16) + b"free" + b"\0" * 8
    n = size - len(ftyp) - len(free)
    if n < 8:
        raise ValueError("size too small for iso box file")
    return ftyp + free + struct.pack(">I", n) + b"mdat" + rng.randbytes(n - 8)


def photo_bytes(kind, size, exif_date=None, seed=0):
    """Return `size` bytes of a valid-looking jpeg, png, mp4, mov or heic file."""
    if kind == "jpeg":
        data = _jpeg(size, exif_date, seed)
    elif kind == "png":
        data = _png(size, seed)
    elif kind == "mp4":
        data = _bmff(size, b"isom", seed)
    elif kind == "mov":
        data = _bmff(size, b"qt  ", seed)
    elif kind == "heic":
        data = _bmff(size, b"heic", seed)
    else:
        raise ValueError("unknown kind: " + kind)
    assert len(data) == size
    return data
