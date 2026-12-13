"""Types shared by the file system readers (fs_ntfs, fs_fat) and files.py.

A reader works on the rescue copy, never on the disk:
  read(pos, n) -> bytes      whole-disk position; parts not read yet come back as zeros
  state_at(pos, n) -> dict   bytes per map status inside [pos, pos+n): '+' read, '?' not tried,
                             '*' '/' '-' bad or waiting for trim/scrape. Missing keys are 0.
"""
from dataclasses import dataclass, field


@dataclass
class Entry:
    path: str                    # inside the partition, '\'-joined raw names (cleaned only at take-out)
    is_dir: bool
    size: int
    mtime: float | None
    extents: list[tuple[int, int, int]] | None   # (file_offset, disk_pos, length); holes = zeros; None = unreadable -> Lost
    resident: bytes | None = None   # NTFS small files kept inside the record
    valid: int | None = None        # NTFS initialised size; bytes past it read as zeros
    note: str = ""                  # "compressed", "encrypted", "name only (record unreadable)", "broken chain"
    extra: dict = field(default_factory=dict)


def is_read(state_at, pos, n):
    """True when every byte of [pos, pos+n) is in the copy."""
    return n <= 0 or state_at(pos, n).get('+', 0) >= n


def not_tried(state_at, ranges):
    """The ranges (pos, n) that still hold any '?' byte, merged and rounded out to 4 KiB."""
    out = []
    for pos, n in ranges:
        if n > 0 and state_at(pos, n).get('?', 0):
            out.append((pos, n))
    return merge(out)


def merge(ranges, align=4096):
    rs = sorted(((p // align) * align, -(-(p + n) // align) * align) for p, n in ranges if n > 0)
    out = []
    for a, b in rs:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b - a) for a, b in out]


def gb(n):
    """Disk sizes as the box says (1 GB = 10^9 bytes), for labels."""
    return f"{n / 1e9:.0f} GB" if n >= 10e9 else f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"
