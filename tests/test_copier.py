import itertools
import os
import random
import threading

import pytest

from disk_rescue import copier
from disk_rescue.copier import SEC, Copier, FileSource, Map, RescueError, Stopped
from disk_rescue.store import DriveFull, Store

MB = 1 << 20
SIZE = 64 * MB
P = 4 * MB               # store piece size, so runs cross many pieces
BLK = 4096


@pytest.fixture(scope="module")
def disk():
    return random.Random(7).randbytes(SIZE)


class Rig:
    """One fake failing disk, its store and its map in tmp_path."""

    def __init__(self, tmp_path, disk):
        self.tmp, self.disk = tmp_path, disk
        self.src_path = str(tmp_path / "disk.bin")
        with open(self.src_path, "wb") as f:
            f.write(disk)
        self.map_path = str(tmp_path / "rescue.map")
        self.folder = str(tmp_path / "copy")
        self.lines, self.t = [], [0.0]
        self.store = None

    def source(self, **kw):
        return FileSource(self.src_path, SIZE, **kw)

    def copier(self, src=None, store=None, stop=None, **kw):
        if self.store:
            self.store.close()
        self.store = store or Store(self.folder, SIZE, piece=P)
        kw.setdefault("clock", lambda: self.t[0])
        kw.setdefault("sleep", self.advance)
        return Copier(src or self.source(), self.store, self.map_path, log=self.lines.append,
                      stop=stop or threading.Event(), **kw)

    def advance(self, s):
        self.t[0] += s

    def image(self):
        return self.store.read(0, SIZE)

    def map(self):
        return Map.load(self.map_path, SIZE)


@pytest.fixture
def rig(tmp_path, disk):
    r = Rig(tmp_path, disk)
    yield r
    if r.store:
        r.store.close()


def blocks(bad):
    """The 4 KiB blocks a planted bad range ruins, as [(start, end)]."""
    out = set()
    for a, b in bad:
        out.update(range(a // BLK * BLK, b, BLK))
    return [(q, q + BLK) for q in sorted(out)]


def check_image(rig, bad):
    img, ruined = rig.image(), blocks(bad)
    want = bytearray(rig.disk)
    for a, b in ruined:
        want[a:b] = bytes(b - a)
    assert img == want
    m = rig.map()
    assert m.total('-') == len(ruined) * BLK, m.b
    assert m.total('+') == SIZE - len(ruined) * BLK, m.b
    for a, b in ruined:
        assert m.state_at(a, b - a) == {'-': BLK}


# --- the 5 proven tests, on FileSource and the Store ------------------------------------------
def test_map_against_per_sector_model():
    rnd = random.Random(1)
    for _ in range(200):
        n = rnd.randint(1, 60)
        m, model = Map(n * SEC), ['?'] * n
        for _ in range(rnd.randint(1, 40)):
            a = rnd.randrange(n)
            b = rnd.randint(a + 1, n)
            st = rnd.choice('?*/-+')
            m.mark(a * SEC, (b - a) * SEC, st)
            model[a:b] = [st] * (b - a)
            flat = []
            for p, s, x in m.b:
                assert s > 0 and p % SEC == 0
                flat += [x] * (s // SEC)
            assert flat == model
            assert all(m.b[i][2] != m.b[i + 1][2] for i in range(len(m.b) - 1))
            assert all(m.b[i][0] + m.b[i][1] == m.b[i + 1][0] for i in range(len(m.b) - 1))


def test_bad_spots_then_resume_with_retry(rig):
    bad = [(5 * MB + 1024, 5 * MB + 5120), (30 * MB, 30 * MB + 512), (63 * MB + 7 * SEC, 63 * MB + 9 * SEC)]
    c = rig.copier(rig.source(bad=bad))
    c.run()
    c.close()
    check_image(rig, bad)
    c = rig.copier()                                # bad spots now readable
    c.run(retries=1)
    c.close()
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_dense_damaged_patch(rig):
    bad = [(m * MB + 4096, m * MB + 4608) for m in range(8, 40, 2)]
    c = rig.copier(rig.source(bad=bad))
    c.run()
    c.close()
    check_image(rig, bad)


def test_resume_mid_pass_one_fills_gap_behind(rig):
    s = Store(rig.folder, SIZE, piece=P)
    s.write(MB, rig.disk[MB:10 * MB])
    s.close()
    with open(rig.map_path, "w") as f:
        f.write(f"# test\n0x{10 * MB:X} ? 1\n0x0 0x{MB:X} ?\n0x{MB:X} 0x{9 * MB:X} +\n"
                f"0x{10 * MB:X} 0x{SIZE - 10 * MB:X} ?\n")
    src = rig.source()
    c = rig.copier(src)
    assert c.resume_pos == 10 * MB
    c.run(passes=("1",))
    assert src.reads == 54                          # pass 1 started at the saved point
    assert rig.map().regions('?') == [(0, MB)]
    c.run()
    c.close()
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_domain_reads_only_target_areas(rig):
    tb = (21 * MB, 21 * MB + 512)
    c = rig.copier(rig.source(bad=[tb]))
    c.domain = [(3 * MB + 100, 1000), (20 * MB, 5 * MB), (22 * MB, MB)]   # unaligned ends on purpose
    c.run()
    c.close()
    want = [(3 * MB, BLK), (20 * MB, 5 * MB)]
    m, img = rig.map(), rig.image()
    assert m.total('-') == BLK and m.total('+') == sum(n for _, n in want) - BLK
    assert m.total('?') == SIZE - sum(n for _, n in want)
    for a, n in want:
        exp = bytearray(rig.disk[a:a + n])
        if a <= tb[0] < a + n:
            exp[tb[0] - a:tb[0] - a + BLK] = bytes(BLK)
        assert img[a:a + n] == exp
    assert any("your files: not tried" in ln for ln in rig.lines)


# --- new behaviour ---------------------------------------------------------------------------
def test_wrong_size_disk_refused_at_start(rig):
    with pytest.raises(RescueError) as e:
        rig.copier(FileSource(rig.src_path, SIZE + BLK))
    assert e.value.code == "open"


def test_step_follows_big_sectors(rig):
    src = rig.source(bad=[(9 * MB, 9 * MB + 512)])
    src.sector = 8192
    c = rig.copier(src)
    assert c.step == 8192
    c.run()
    assert rig.map().total('-') == 8192


def test_bad_spot_only_pass_three_reaches(rig):
    # Pass 1 skips 1 MiB after A, then 2 MiB after B; pass 2 meets C at the top of that 2 MiB gap
    # and skips its lower half, so only pass 3 reads D.
    a, b, cc, d = 10 * MB, 12 * MB, 14 * MB + MB // 2, 13 * MB + MB // 2
    bad = [(x, x + 512) for x in (a, b, cc, d)]
    c = rig.copier(rig.source(bad=bad))
    c.run(passes=("1", "2", "trim", "scrape"))
    assert c.map.state_at(13 * MB, MB) == {'?': MB}
    assert c.map.total('-') == 3 * BLK
    c.run(passes=("3", "trim", "scrape"))
    c.close()
    check_image(rig, bad)


def test_default_pass_order_handles_pass_three_spots(rig):
    bad = [(x, x + 512) for x in (10 * MB, 12 * MB, 14 * MB + MB // 2, 13 * MB + MB // 2)]
    c = rig.copier(rig.source(bad=bad))
    c.run()
    c.close()
    check_image(rig, bad)


class CountStore(Store):
    def __init__(self, *a, after=None, **kw):
        super().__init__(*a, **kw)
        self.writes, self.after = 0, after

    def write(self, pos, data):
        self.writes += 1
        super().write(pos, data)
        if self.after:
            self.after(self.writes)


def test_stop_saves_and_resumes(rig):
    stop = threading.Event()
    store = CountStore(rig.folder, SIZE, piece=P, after=lambda n: n == 10 and stop.set())
    c = rig.copier(store=store, stop=stop)
    with pytest.raises(Stopped):
        c.run()
    c.close()
    m = rig.map()
    assert m.regions('+') == [(0, 10 * MB)] and m.resume == (9 * MB, '?', 1)
    src = rig.source()
    c = rig.copier(src)
    c.run()
    c.close()
    assert src.reads == 54                          # nothing read twice
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_drop_off_then_reconnect(rig):
    seen = []

    def sleep(s):
        seen.append(os.path.exists(rig.map_path))   # the map was saved before the wait
        rig.advance(s)

    c = rig.copier(rig.source(drop=[(5, 2)]), sleep=sleep)
    c.run()
    c.close()
    assert seen == [True, True] and c.drops == 1 and c.errors == 1
    assert any("dropped off" in ln for ln in rig.lines) and any("is back" in ln for ln in rig.lines)
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_drop_off_then_found_under_new_path(rig):
    new = str(rig.tmp / "disk-renumbered.bin")

    def sleep(s):
        if os.path.exists(rig.src_path):
            os.replace(rig.src_path, new)           # the disk comes back under another number
        rig.advance(s)

    src = rig.source(drop=[(5, 1)])
    c = rig.copier(src, sleep=sleep, refind=lambda: new)
    c.run()
    c.close()
    assert src.path == new and c.drops == 1 and rig.t[0] >= 30
    assert any("new number" in ln for ln in rig.lines)
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_swapped_disk_of_other_size_refused_and_waits(rig):
    other = str(rig.tmp / "other.bin")
    with open(other, "wb") as f:
        f.write(bytes(SIZE // 2))
    away = str(rig.tmp / "away.bin")
    calls = []

    def sleep(s):
        calls.append(s)
        if len(calls) == 1:
            os.replace(rig.src_path, away)          # the right disk is gone a while
        if len(calls) == 20:
            os.replace(away, rig.src_path)
        rig.advance(s)

    refinds = []
    src = rig.source(drop=[(5, 1)])
    c = rig.copier(src, sleep=sleep, refind=lambda: refinds.append(1) or other)
    c.run()
    c.close()
    assert len(refinds) >= 3 and len(calls) == 20 and src.path == rig.src_path
    assert not any("new number" in ln for ln in rig.lines)
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


def test_stop_while_waiting_for_disk(rig):
    stop = threading.Event()
    c = rig.copier(rig.source(drop=[(5, 1000)]), stop=stop, sleep=lambda s: stop.set())
    with pytest.raises(Stopped):
        c.run()
    c.close()
    assert rig.map().regions('+') == [(0, 4 * MB)]


def test_domain_grown_mid_run(rig):
    box = {}

    def grow(n):
        if n == 1:
            box["c"].domain = [(2 * MB, MB), (30 * MB, 3 * MB)]

    c = box["c"] = rig.copier(store=CountStore(rig.folder, SIZE, piece=P, after=grow))
    c.domain = [(2 * MB, MB)]
    c.run()
    c.close()
    m = rig.map()
    assert m.regions('+') == [(2 * MB, MB), (30 * MB, 3 * MB)] and m.total('?') == SIZE - 4 * MB
    assert rig.image()[30 * MB:33 * MB] == rig.disk[30 * MB:33 * MB]


def test_pieces_exist_only_where_read(rig):
    c = rig.copier()
    c.domain = [(9 * MB, 2 * MB), (40 * MB, BLK)]
    c.run()
    c.close()
    assert sorted(os.listdir(rig.folder)) == ["piece-00002.bin", "piece-00010.bin"]


def test_deleted_piece_read_again_on_resume(rig):
    c = rig.copier()
    c.run()
    c.close()
    rig.store.close()
    os.remove(os.path.join(rig.folder, "piece-00003.bin"))
    src = rig.source()
    c = rig.copier(src)
    assert c.map.regions('?') == [(3 * P, P)]
    c.run()
    c.close()
    assert src.reads == 4
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


class FullStore(Store):
    def __init__(self, *a, full_after, flush_full=False, **kw):
        super().__init__(*a, **kw)
        self.n, self.full_after, self.flush_full = 0, full_after, flush_full

    def write(self, pos, data):
        self.n += 1
        if self.n > self.full_after:
            raise DriveFull("full")
        super().write(pos, data)

    def flush(self):
        if self.flush_full and self.n > self.full_after:
            raise DriveFull("full")
        super().flush()


@pytest.mark.parametrize("flush_full", [False, True])
def test_full_drive_stops_without_marking_bad(rig, flush_full):
    c = rig.copier(store=FullStore(rig.folder, SIZE, piece=P, full_after=6, flush_full=flush_full))
    with pytest.raises(RescueError) as e:
        c.run()
    c.close()
    assert e.value.code == "full" and "full" in e.value.text
    m = rig.map()
    assert m.total('-') == m.total('*') == m.total('/') == 0
    assert m.total('+') == (0 if flush_full else 6 * MB)
    c = rig.copier()                                # space freed: continue
    c.run()
    c.close()
    assert rig.image() == rig.disk and rig.map().total('+') == SIZE


class TrackStore(Store):
    """Remembers which bytes have really been flushed; flush number fail_at fails."""

    def __init__(self, *a, fail_at, **kw):
        super().__init__(*a, **kw)
        self.dirty, self.clean, self.flushes, self.fail_at = [], Map(SIZE), 0, fail_at

    def write(self, pos, data):
        super().write(pos, data)
        self.dirty.append((pos, len(data)))

    def flush(self):
        self.flushes += 1
        if self.flushes == self.fail_at:
            raise OSError(5, "save drive unplugged")
        super().flush()
        for p, n in self.dirty:
            self.clean.mark(p, n, '+')
        self.dirty = []


def test_map_never_claims_unflushed_data(rig, monkeypatch):
    store = TrackStore(rig.folder, SIZE, piece=P, fail_at=3)
    saves, real_save = [], Map.save

    def save(m, *a):
        for p, s in m.regions('+'):
            assert store.clean.state_at(p, s) == {'+': s}, (p, s)
        saves.append(1)
        real_save(m, *a)

    monkeypatch.setattr(Map, "save", save)
    clock = itertools.count()                       # one second per look: a map save every ~30 reads
    c = rig.copier(store=store, clock=lambda: next(clock))
    with pytest.raises(OSError):
        c.run()
    assert len(saves) == 3 and store.flushes == 3
    c.run()
    c.close()
    assert len(saves) > 4 and rig.image() == rig.disk
