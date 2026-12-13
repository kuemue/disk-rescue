import csv
import os
import threading

from disk_rescue.files import clean_name, file_state, results, safe_paths, save_list, take_out
from disk_rescue.fs_common import Entry

DISK = bytes((i * 13 + 7) % 251 for i in range(1 << 16))
LABEL = "Partition 1, NTFS, 1 GB"


def fake(ranges):
    """read/state_at over DISK, where only the (pos, n) ranges count as read."""
    def state_at(pos, n):
        got = sum(max(0, min(pos + n, p + s) - max(pos, p)) for p, s in ranges)
        return {'+': got, '?': n - got}

    def read(pos, n):
        out = bytearray(n)
        for p, s in ranges:
            lo, hi = max(pos, p), min(pos + n, p + s)
            if hi > lo:
                out[lo - pos:hi - pos] = DISK[lo:hi]
        return bytes(out)

    return read, state_at


ALL = [(0, len(DISK))]


def f(path, size, extents, **kw):
    return Entry(path=path, is_dir=False, size=size, mtime=kw.pop("mtime", None), extents=extents, **kw)


def run(tmp_path, entries, ranges=ALL, stop=None, log=None):
    read, state_at = fake(ranges)
    logs = []
    c = take_out(entries, read, state_at, str(tmp_path / "Files"), LABEL, stop or threading.Event(),
                 log=log or logs.append)
    return c, logs


def out(tmp_path, *parts):
    return tmp_path / "Files" / LABEL / os.path.join(*parts)


def all_files(tmp_path):
    return sorted(os.path.relpath(os.path.join(d, n), tmp_path) for d, _, ns in os.walk(tmp_path) for n in ns)


# --- state -----------------------------------------------------------------

def test_state_saved_partly_lost():
    _, st = fake([(0, 1000)])
    assert file_state(f("a", 1000, [(0, 0, 1000)]), st) == ("saved", 100)
    assert file_state(f("a", 2000, [(0, 500, 1000), (1000, 1500, 1000)]), st) == ("partly", 25)
    assert file_state(f("a", 1000, [(0, 5000, 1000)]), st) == ("lost", 0)
    assert file_state(f("a", 1000, None), st) == ("lost", 0)
    assert file_state(f("a", 0, []), st) == ("saved", 100)
    # holes (no extent for 1000..3000) count as saved
    assert file_state(f("a", 3000, [(0, 0, 1000)]), st) == ("saved", 100)
    # bytes past valid need no reading
    assert file_state(f("a", 2000, [(0, 0, 1000), (1000, 5000, 1000)], valid=1000), st) == ("saved", 100)
    assert file_state(f("a", 5, None, resident=b"hello"), st) == ("saved", 100)


# --- safe paths ------------------------------------------------------------

def test_bad_characters_become_underscore():
    assert clean_name('a<b>c:d"e/f\\g|h?i*j') == "a_b_c_d_e_f_g_h_i_j"
    assert clean_name("tab\there\x01") == "tab_here_"


def test_trailing_dots_and_spaces_cut():
    assert clean_name("name. . ") == "name"
    assert clean_name("report.txt  ") == "report.txt"


def test_dot_dotdot_empty_become_underscore():
    assert clean_name(".") == "_"
    assert clean_name("..") == "_"
    assert clean_name("") == "_"
    assert clean_name(" ") == "_"


def test_reserved_names_get_underscore():
    assert clean_name("CON") == "CON_"
    assert clean_name("con.txt") == "con_.txt"
    assert clean_name("Lpt9.tar.gz") == "Lpt9_.tar.gz"
    assert clean_name("COM1") == "COM1_"
    assert clean_name("nul") == "nul_"
    assert clean_name("CONSOLE.txt") == "CONSOLE.txt"
    assert clean_name("COM0") == "COM0"


def test_names_equal_apart_from_case_get_numbers(tmp_path):
    es = [f("Docs\\Report.txt", 10, [(0, 0, 10)]), f("Docs\\report.TXT", 10, [(0, 10, 10)]),
          f("docs\\REPORT.txt", 10, [(0, 20, 10)])]
    sp = safe_paths(es)
    # "docs" folder is the same folder as "Docs" by case, so it gets its own name too
    assert sp["Docs\\Report.txt"] == os.path.join("Docs", "Report.txt")
    assert sp["Docs\\report.TXT"] == os.path.join("Docs", "report (2).TXT")
    assert sp["docs\\REPORT.txt"] == os.path.join("docs (2)", "REPORT.txt")
    c, _ = run(tmp_path, es)
    assert c["saved"] == 3
    assert out(tmp_path, "Docs", "report (2).TXT").read_bytes() == DISK[10:20]


def test_traversal_names_stay_inside(tmp_path):
    es = [f("..\\..\\x", 10, [(0, 0, 10)]), f("..\\..\\..\\Windows\\evil.dll", 4, [(0, 0, 4)]),
          f("a/../../b", 4, [(0, 0, 4)])]
    c, _ = run(tmp_path, es)
    assert c["saved"] == 3
    assert out(tmp_path, "_", "_", "x").read_bytes() == DISK[:10]
    assert out(tmp_path, "_", "_", "_", "Windows", "evil.dll").exists()
    assert out(tmp_path, "a_.._.._b").exists()
    assert all(p.startswith("Files") for p in all_files(tmp_path))


def test_path_outside_root_is_skipped_and_logged(tmp_path, monkeypatch):
    import disk_rescue.files as files
    monkeypatch.setattr(files, "safe_paths", lambda es: {e.path: os.path.join("..", "..", "x") for e in es})
    c, logs = run(tmp_path, [f("x", 4, [(0, 0, 4)])])
    assert c["skipped"] == 1 and c["saved"] == 0
    assert "leaves" in logs[0]
    assert all_files(tmp_path) == []


# --- take-out --------------------------------------------------------------

def test_long_path(tmp_path):
    deep = "\\".join(["folder with a long name number %02d" % i for i in range(9)]) + "\\file.bin"
    e = f(deep, 3000, [(0, 100, 3000)])
    c, _ = run(tmp_path, [e])
    assert c["saved"] == 1
    p = out(tmp_path, *deep.split("\\"))
    assert len(str(p)) > 260
    with open("\\\\?\\" + str(p) if os.name == "nt" else p, "rb") as fh:
        assert fh.read() == DISK[100:3100]


def test_missing_parts_are_zeros_and_partly_name(tmp_path):
    e = f("Photos\\beach.jpg", 3000, [(0, 0, 1000), (1000, 4000, 1000), (2000, 2000, 1000)])
    c, _ = run(tmp_path, [e], ranges=[(0, 1000), (2000, 1000)])
    assert c["partly"] == 1
    assert not out(tmp_path, "Photos", "beach.jpg").exists()
    got = out(tmp_path, "Photos", "beach (partly saved).jpg").read_bytes()
    assert got == DISK[0:1000] + bytes(1000) + DISK[2000:3000]


def test_partly_replaced_by_saved(tmp_path):
    e = f("a\\doc.txt", 2000, [(0, 0, 2000)])
    run(tmp_path, [e], ranges=[(0, 1000)])
    assert out(tmp_path, "a", "doc (partly saved).txt").exists()
    c, _ = run(tmp_path, [e])
    assert c["saved"] == 1
    assert out(tmp_path, "a", "doc.txt").read_bytes() == DISK[:2000]
    assert not out(tmp_path, "a", "doc (partly saved).txt").exists()


def test_partly_file_refreshed_when_more_is_read(tmp_path):
    e = f("a\\doc.txt", 2000, [(0, 0, 2000)])
    run(tmp_path, [e], ranges=[(0, 500)])
    c, _ = run(tmp_path, [e], ranges=[(0, 1500)])
    assert c["partly"] == 1
    assert out(tmp_path, "a", "doc (partly saved).txt").read_bytes() == DISK[:1500] + bytes(500)


def test_skip_when_unchanged(tmp_path):
    e = f("doc.txt", 500, [(0, 0, 500)])
    assert run(tmp_path, [e])[0]["saved"] == 1
    c, _ = run(tmp_path, [e])
    assert c["skipped"] == 1 and c["saved"] == 0


def test_mtime_set(tmp_path):
    e = f("doc.txt", 10, [(0, 0, 10)], mtime=1577934246.0)
    run(tmp_path, [e])
    assert os.path.getmtime(out(tmp_path, "doc.txt")) == 1577934246.0


def test_bytes_past_valid_are_zeros(tmp_path):
    e = f("db.bin", 3000, [(0, 0, 3000)], valid=1200)
    c, _ = run(tmp_path, [e])
    assert c["saved"] == 1
    assert out(tmp_path, "db.bin").read_bytes() == DISK[:1200] + bytes(1800)


def test_resident_file(tmp_path):
    e = f("small.txt", 5, None, resident=b"hello")
    c, _ = run(tmp_path, [e], ranges=[])
    assert c["saved"] == 1
    assert out(tmp_path, "small.txt").read_bytes() == b"hello"


def test_empty_file_and_dirs(tmp_path):
    es = [Entry("Empty Folder", True, 0, None, []), f("zero.txt", 0, [])]
    c, _ = run(tmp_path, es)
    assert c["saved"] == 1
    assert out(tmp_path, "Empty Folder").is_dir()
    assert out(tmp_path, "zero.txt").read_bytes() == b""


def test_lost_file_not_written(tmp_path):
    es = [f("gone.txt", 100, None, note="name only (record unreadable)"), f("unread.txt", 100, [(0, 0, 100)])]
    c, _ = run(tmp_path, es, ranges=[])
    assert c["lost"] == 2
    assert all_files(tmp_path) == []


def test_part_never_left_behind(tmp_path):
    big = f("big.bin", 3 << 20, [(0, 0, 3 << 20)])
    stop = threading.Event()
    calls = []

    def read(pos, n):
        calls.append(n)
        if len(calls) == 2:
            stop.set()
        return bytes(n)

    _, st = fake([(0, 3 << 20)])
    c = take_out([big], read, st, str(tmp_path / "Files"), LABEL, stop, log=lambda m: None)
    assert c["stopped"] is True
    assert all_files(tmp_path) == []

    def broken(pos, n):
        raise OSError("store gone")

    c = take_out([big], broken, st, str(tmp_path / "Files"), LABEL, threading.Event(), log=lambda m: None)
    assert c["skipped"] == 1
    assert all_files(tmp_path) == []


def test_stop_before_first_file(tmp_path):
    stop = threading.Event()
    stop.set()
    c, _ = run(tmp_path, [f("a.txt", 10, [(0, 0, 10)])], stop=stop)
    assert c["stopped"] is True and c["saved"] == 0


# --- results and list ------------------------------------------------------

ENTRIES = [
    Entry("Photos", True, 0, None, []),
    f("Photos\\beach.jpg", 1000, [(0, 0, 1000)]),
    f("Photos\\2023\\raya.jpg", 2000, [(0, 0, 2000)]),
    f("Documents\\notes.txt", 100, None),
    f("readme.txt", 10, [(0, 0, 10)]),
]


def test_results_ticked():
    _, st = fake([(0, 1000)])
    rows = results(ENTRIES, st, ["Photos"])
    assert rows == [
        {"folder": "Photos", "file": "beach.jpg", "size": 1000, "result": "saved", "percent": 100},
        {"folder": "Photos\\2023", "file": "raya.jpg", "size": 2000, "result": "partly", "percent": 50},
    ]
    assert len(results(ENTRIES, st, None)) == 4
    assert len(results(ENTRIES, st, [])) == 4
    assert [r["file"] for r in results(ENTRIES, st, ["documents"])] == ["notes.txt"]
    assert results(ENTRIES, st, ["Pho"]) == []


def test_csv_header_and_bom(tmp_path):
    _, st = fake(ALL)
    rows = results(ENTRIES + [f("Wedding\\喜宴.jpg", 10, [(0, 0, 10)])], st, None)
    p = tmp_path / "rescue-list.csv"
    save_list(rows, str(p))
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with open(p, encoding="utf-8-sig", newline="") as fh:
        got = list(csv.reader(fh))
    assert got[0] == ["folder", "file", "size", "result", "percent"]
    assert got[-1] == ["Wedding", "喜宴.jpg", "10", "saved", "100"]


def test_csv_cells_never_start_a_formula(tmp_path):
    rows = [{"folder": "=cmd", "file": "@x.txt", "size": 1, "result": "saved", "percent": 100}]
    p = tmp_path / "rescue-list.csv"
    save_list(rows, str(p))
    line = p.read_text(encoding="utf-8-sig").splitlines()[1]
    assert line.startswith("'=cmd,'@x.txt,1,")
