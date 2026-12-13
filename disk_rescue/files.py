"""Take files out of the rescue copy into <rescue>\\Files\\<partition label>\\<path>, and list results.

Works only through read(pos, n) and state_at(pos, n) (see fs_common). Writes nothing outside files_root.
"""
import csv
import os

CHUNK = 1 << 20
PARTLY = " (partly saved)"
BAD_CHARS = set('<>:"/\\|?*') | {chr(i) for i in range(32)}
RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}


def _limit(entry):
    """Bytes that hold data; past entry.valid the file reads as zeros."""
    return entry.size if entry.valid is None else min(entry.size, entry.valid)


def _pieces(entry):
    """(file_offset, disk_pos, length) of each extent, clipped to the bytes that hold data."""
    lim = _limit(entry)
    for fo, pos, n in entry.extents:
        n = min(n, lim - fo)
        if n > 0:
            yield fo, pos, n


def file_state(entry, state_at):
    """("saved"|"partly"|"lost", percent). Holes and bytes past valid count as saved."""
    if entry.resident is not None:
        return "saved", 100
    if entry.extents is None:
        return "lost", 0
    total = got = 0
    for _, pos, n in _pieces(entry):
        total += n
        got += min(state_at(pos, n).get('+', 0), n)
    if got >= total:
        return "saved", 100
    if got == 0:
        return "lost", 0
    return "partly", min(99, max(1, got * 100 // total))


def clean_name(name):
    """One path part made safe for Windows."""
    s = "".join("_" if c in BAD_CHARS else c for c in name).rstrip(". ")
    if not s:
        return "_"
    i = s.find(".")
    stem, ext = (s, "") if i < 0 else (s[:i], s[i:])
    if stem.rstrip(" ").upper() in RESERVED:
        s = stem + "_" + ext
    return s


def _numbered(name, k):
    stem, ext = os.path.splitext(name)
    return f"{stem} ({k}){ext}"


def safe_paths(entries):
    """Raw partition path -> safe relative path. Names equal apart from case in one folder get " (2)", " (3)"."""
    out, taken = {"": ""}, {}
    for e in entries:
        parts = e.path.split("\\")
        for i in range(len(parts)):
            raw = "\\".join(parts[:i + 1])
            if raw in out:
                continue
            parent = out["\\".join(parts[:i])]
            used = taken.setdefault(parent.lower(), set())
            name, k = clean_name(parts[i]), 1
            cand = name
            while cand.lower() in used:
                k += 1
                cand = _numbered(name, k)
            used.add(cand.lower())
            out[raw] = os.path.join(parent, cand) if parent else cand
    return out


def _long(p):
    """Absolute path with the \\\\?\\ prefix so paths past 260 characters work on Windows."""
    p = os.path.abspath(p)
    if os.name != "nt" or p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def _partly_name(path):
    stem, ext = os.path.splitext(path)
    return stem + PARTLY + ext


def _write(entry, read, dest, stop):
    """Write entry to dest via dest.part. Returns False (and leaves nothing) when stopped."""
    part = dest + ".part"
    try:
        with open(part, "wb") as f:
            if entry.resident is not None:
                f.write(entry.resident[:_limit(entry)])
            else:
                for fo, pos, n in _pieces(entry):
                    for k in range(0, n, CHUNK):
                        if stop.is_set():
                            return False
                        f.seek(fo + k)
                        f.write(read(pos + k, min(CHUNK, n - k)))
            f.truncate(entry.size)  # missing tail, holes and bytes past valid stay zeros
        os.replace(part, dest)
        part = None
        return True
    finally:
        if part and os.path.exists(part):
            os.remove(part)


def take_out(entries, read, state_at, files_root, label, stop, log=print):
    """Copy every readable file out. Returns counts {"saved","partly","lost","skipped","stopped"}."""
    counts = {"saved": 0, "partly": 0, "lost": 0, "skipped": 0, "stopped": False}
    root = os.path.abspath(files_root)
    base = os.path.join(root, clean_name(label))
    paths = safe_paths(entries)
    for e in entries:
        if stop.is_set():
            counts["stopped"] = True
            return counts
        dest = os.path.join(base, paths[e.path])
        if os.path.commonpath([root, os.path.abspath(dest)]) != root:
            log(f"Skipped (path leaves the Files folder): {e.path}")
            counts["skipped"] += 1
            continue
        if e.is_dir:
            os.makedirs(_long(dest), exist_ok=True)
            continue
        state, _ = file_state(e, state_at)
        if state == "lost":
            counts["lost"] += 1
            continue
        target = _long(dest if state == "saved" else _partly_name(dest))
        try:
            # a partly file is written again: a later pass may have read more of it
            if state == "saved" and os.path.isfile(target) and os.path.getsize(target) == e.size:
                counts["skipped"] += 1
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if not _write(e, read, target, stop):
                    counts["stopped"] = True
                    return counts
                if e.mtime is not None:
                    os.utime(target, (e.mtime, e.mtime))
                counts[state] += 1
            old = _long(_partly_name(dest))
            if state == "saved" and os.path.exists(old):
                os.remove(old)
        except OSError as err:
            log(f"Could not write {e.path}: {err}")
            counts["skipped"] += 1
    return counts


def results(entries, state_at, ticked=None):
    """Rows {folder, file, size, result, percent} for the files under any ticked folder (none = all)."""
    tops = [t.strip("\\").lower() for t in ticked or []]
    rows = []
    for e in entries:
        if e.is_dir:
            continue
        p = e.path.lower()
        if tops and "" not in tops and not any(p.startswith(t + "\\") or p == t for t in tops):
            continue
        folder, _, name = e.path.rpartition("\\")
        result, percent = file_state(e, state_at)
        rows.append({"folder": folder, "file": name, "size": e.size, "result": result, "percent": percent})
    return rows


def save_list(rows, csv_path):
    """rescue-list.csv for Excel: utf-8 with BOM so non-English names show right."""
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["folder", "file", "size", "result", "percent"])
        w.writeheader()
        for r in rows:
            # names come from a damaged disk: a leading = + - @ must not run as an Excel formula
            w.writerow({k: "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v
                        for k, v in r.items()})
