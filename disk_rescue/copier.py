"""The copier: reads a failing disk read-only into the Store, with GNU ddrescue's method.

Ported from the proven tool that saved a real failing disk. It saves the good areas first, skips past
bad spots, and keeps a map in GNU ddrescue's mapfile format. A stop, a crash or a drop-off only
pauses the copy: run it again on the same map and it continues.

Changes from the proven tool (each has a test in tests/test_copier.py):
- the copy goes into 1 GiB pieces (store.Store), flushed before every map save;
- trim and scrape work in 4 KiB steps, and pass 3 comes after a first trim and scrape;
- a stop flag, a log callback and plain-English errors replace Ctrl+C, print and sys.exit;
- a drop-off reopens the disk every 5 s and looks for it under a new path every 30 s.
"""
import ctypes
import os
import sys
import threading
import time
from bisect import bisect_right

from .fs_common import merge
from .store import DriveFull

SEC = 512
STEP = 4096              # trim and scrape step (lessons: raw reads stay 4 KiB aligned)
CHUNK = 1 << 20          # 1 MiB reads in the copy passes
MIN_SKIP = 1 << 20       # first jump after a bad or slow read
MAX_SKIP = 1 << 30       # jumps double up to 1 GiB
CLEAN_RUN = 64 << 20     # jumps shrink back only after this much clean reading
SAVE_EVERY = 30          # seconds between map saves
SHOW_EVERY = 10          # seconds between progress lines
PASSES = ("1", "2", "trim", "scrape", "3", "trim", "scrape")

# Win32 errors that mean the disk dropped off, not a bad spot: wait, reopen, retry.
GONE = {2, 3, 6, 21, 55, 433, 483, 1110, 1167}
GENERIC_READ = 0x80000000
OPEN_EXISTING = 3

# GNU ddrescue's current_status / current_pass for each of our passes
_PASS_STATE = {"1": ("?", 1), "2": ("?", 2), "3": ("?", 3), "trim": ("*", 1), "scrape": ("/", 1)}


class Stopped(Exception):
    """The stop flag was set. The map is saved; running again continues."""


class RescueError(Exception):
    """A problem the person must act on. code is for the window; text is plain English."""

    def __init__(self, code, text):
        super().__init__(text)
        self.code, self.text = code, text


# ---------------------------------------------------------------------------------------------
class Map:
    """Sorted, gap-free list of [pos, size, status] blocks, statuses as in GNU ddrescue:
    '?' not tried, '*' not trimmed, '/' not scraped, '-' bad sector, '+' rescued."""

    def __init__(self, size):
        self.size = size
        self.b = [[0, size, '?']]
        self.resume = (0, '?', 1)

    def mark(self, pos, size, st):
        if size <= 0:
            return
        b, end = self.b, pos + size
        i = bisect_right(b, pos, key=lambda x: x[0]) - 1
        j = i
        while j < len(b) and b[j][0] < end:
            j += 1
        first, last = b[i], b[j - 1]
        new = []
        if first[0] < pos:
            new.append([first[0], pos - first[0], first[2]])
        new.append([pos, size, st])
        if last[0] + last[1] > end:
            new.append([end, last[0] + last[1] - end, last[2]])
        b[i:j] = new
        k, hi = max(i - 1, 0), i + len(new)
        while k < hi and k + 1 < len(b):
            if b[k][2] == b[k + 1][2]:
                b[k][1] += b[k + 1][1]
                del b[k + 1]
                hi -= 1
            else:
                k += 1

    def regions(self, st):
        return [(p, s) for p, s, x in self.b if x == st]

    def total(self, st):
        return sum(s for _, s, x in self.b if x == st)

    def state_at(self, pos, n):
        """Bytes per status inside [pos, pos+n), as the file system readers want it."""
        out, end, b = {}, pos + n, self.b
        i = max(bisect_right(b, pos, key=lambda x: x[0]) - 1, 0)
        while i < len(b) and b[i][0] < end:
            p, s, x = b[i]
            lo, hi = max(p, pos), min(p + s, end)
            if hi > lo:
                out[x] = out.get(x, 0) + hi - lo
            i += 1
        return out

    def save(self, path, pos, status, passno):
        tmp = path + '.tmp'
        with open(tmp, 'w', newline='\n') as f:
            f.write('# Mapfile. Created by disk-rescue (GNU ddrescue mapfile format)\n')
            f.write(f'# Current time: {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
            f.write('# current_pos  current_status  current_pass\n')
            f.write(f'0x{pos:08X}     {status}               {passno}\n')
            f.write('#      pos        size  status\n')
            for p, s, x in self.b:
                f.write(f'0x{p:08X}  0x{s:08X}  {x}\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path, size):
        bad = RescueError("map", "The saved progress file does not match this disk. Nothing was changed.")
        try:
            with open(path) as f:
                rows = [ln.split() for ln in f if ln.strip() and not ln.startswith('#')]
            m = cls(size)
            m.b = [[int(p, 16), int(s, 16), x] for p, s, x in rows[1:]]
            m.resume = (int(rows[0][0], 16), rows[0][1], int(rows[0][2])) if rows else (0, '?', 1)
        except (OSError, ValueError, IndexError):
            raise bad from None
        ok = m.b and m.b[0][0] == 0 and all(s > 0 and x in '?*/-+' for _, s, x in m.b)
        ok = ok and all(m.b[i][0] + m.b[i][1] == m.b[i + 1][0] for i in range(len(m.b) - 1))
        if not ok or sum(s for _, s, _ in m.b) != size:
            raise bad
        return m


def clip(regs, dom):
    """The parts of the sorted regions that fall inside the sorted, merged domain."""
    out, j = [], 0
    for p, s in regs:
        e = p + s
        while j < len(dom) and dom[j][0] + dom[j][1] <= p:
            j += 1
        k = j
        while k < len(dom) and dom[k][0] < e:
            lo, hi = max(p, dom[k][0]), min(e, dom[k][0] + dom[k][1])
            if hi > lo:
                out.append((lo, hi - lo))
            k += 1
    return out


# ---------------------------------------------------------------------------------------------
class Source:
    """The failing disk. Only ever read, never written."""
    path = ""
    size = 0
    sector = SEC

    def open(self) -> bool:
        raise NotImplementedError

    def close(self):
        pass

    def read(self, pos, n):
        """(bytes, 0) or (None, winerror)."""
        raise NotImplementedError


class FileSource(Source):
    """A disk image file, for tests and the demo. bad = [(start, end)] byte ranges that fail to read.
    drop = [(after_n_reads, n_fails)]: read number after_n_reads fails as a drop-off (error 21), and the
    next n_fails open() calls fail. open() refuses a file of another size (the wrong-disk guard)."""

    def __init__(self, path, size, bad=(), drop=()):
        self.path, self.size, self.bad = path, size, list(bad)
        self.drop, self.reads, self.fails, self.f = sorted(drop), 0, 0, None

    def open(self):
        self.close()
        if self.fails > 0:
            self.fails -= 1
            return False
        try:
            if os.path.getsize(self.path) != self.size:
                return False
            self.f = open(self.path, 'rb')
        except OSError:
            return False
        return True

    def close(self):
        if self.f:
            self.f.close()
        self.f = None

    def read(self, pos, n):
        self.reads += 1
        if self.drop and self.reads >= self.drop[0][0]:
            self.fails = self.drop.pop(0)[1]
            self.close()
            return None, 21
        if self.f is None:
            return None, 6
        if any(pos < e and s < pos + n for s, e in self.bad):
            return None, 23
        self.f.seek(pos)
        data = self.f.read(n)
        return (data, 0) if data else (None, 38)


if sys.platform == "win32":
    from ctypes import wintypes

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.ReadFile.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    INVALID = wintypes.HANDLE(-1).value

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [('Internal', ctypes.c_void_p), ('InternalHigh', ctypes.c_void_p),
                    ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE)]


class RawDiskSource(Source):
    """A real disk, \\\\.\\PhysicalDriveN, opened with GENERIC_READ only. open() refuses a disk whose
    size, serial or model differ from ident, so a replugged or renumbered wrong disk is never read."""

    def __init__(self, path, ident):
        self.path, self.ident, self.h = path, ident, None
        self.size = ident["size"]

    def open(self):
        from . import disks
        self.close()
        h = k32.CreateFileW(self.path, GENERIC_READ, 3, None, OPEN_EXISTING, 0, None)  # share read+write
        if not h or h == INVALID:
            return False
        try:
            now = disks.identity(h)
        except OSError:
            now = None
        if not now or not disks.same_disk(self.ident, now):
            k32.CloseHandle(h)
            return False
        self.h = h
        return True

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
        self.h = None

    def read(self, pos, n):
        if not self.h:
            return None, 6
        buf = ctypes.create_string_buffer(n)
        ov = OVERLAPPED()
        ov.Offset, ov.OffsetHigh = pos & 0xFFFFFFFF, pos >> 32
        got = wintypes.DWORD(0)
        if k32.ReadFile(self.h, buf, n, ctypes.byref(got), ctypes.byref(ov)):
            return (buf.raw[:got.value], 0) if got.value else (None, 38)
        return None, ctypes.get_last_error()


def _keep_awake(on):
    """R24: the PC does not sleep while a real disk is copied (the screen may still turn off)."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))


# ---------------------------------------------------------------------------------------------
class Copier:
    def __init__(self, source, store, map_path, *, log, stop: threading.Event, refind=None, wait=5.0,
                 refind_every=30.0, clock=time.monotonic, sleep=None, slow=5.0):
        self.src, self.store, self.map_path, self.log, self.stop = source, store, map_path, log, stop
        self.refind, self.wait, self.refind_every, self.slow = refind, wait, refind_every, slow
        self.clock, self.sleep = clock, sleep or stop.wait
        if not source.open():
            raise RescueError("open", "Cannot open the disk, or it is not the same disk as before. "
                                      "Plug it in again and check it is the right one. Nothing was changed.")
        size = source.size
        self.map = Map.load(map_path, size) if os.path.exists(map_path) else Map(size)
        # Resume pass 1 where it stopped; the gaps it skipped behind it wait for passes 2 and 3.
        rp, rs, rn = self.map.resume
        self.resume_pos = rp if (rs, rn) == ('?', 1) else 0
        # A '+' area whose piece file is gone (deleted, or never flushed) is read again.
        # Checked piece by piece, so one lost piece does not send the whole region back.
        for p, s in self.map.regions('+'):
            end = p + s
            while p < end:
                n = min(store.piece - p % store.piece, end - p)
                if not store.has(p, n):
                    self.map.mark(p, n, '?')
                p += n
        self.step = max(STEP, source.sector)
        self._domain = None
        self.pos, self.passname, self.errors, self.drops = 0, "1", 0, 0
        self.waiting = False
        self.pending = []           # '+' marks not yet flushed to the pieces
        self.t0 = self.last_save = self.last_show = clock()
        self.start_rescued = self.map.total('+')

    # --- domain: None = whole disk, else the areas to read (rounded out to 4 KiB, merged) --------
    @property
    def domain(self):
        return self._domain

    @domain.setter
    def domain(self, ranges):
        self._domain = None if ranges is None else [list(r) for r in merge(ranges, STEP)]

    def regions(self, st):
        r = self.map.regions(st)
        dom = self._domain
        return r if dom is None else clip(r, dom)

    # --- reading ---------------------------------------------------------------------------------
    def _check_stop(self):
        if self.stop.is_set():
            raise Stopped()

    def wait_for_disk(self):
        self.drops += 1
        self.waiting = True
        self.save()
        self.src.close()
        self.log('The disk dropped off. Waiting for it to come back (plug it in again if needed).')
        last_refind = self.clock()
        while True:
            self._check_stop()
            if self.src.open():
                break
            if self.refind and self.clock() - last_refind >= self.refind_every:
                last_refind = self.clock()
                new, old = self.refind(), self.src.path
                if new and new != old:
                    self.src.path = new
                    if self.src.open():
                        self.log('Found the same disk under a new number.')
                        break
                    self.src.path = old
            self.sleep(self.wait)
        self.waiting = False
        self.log('The disk is back. Continuing.')

    def read(self, pos, n):
        data, err = self.src.read(pos, n)
        if data:
            return data
        if err in GONE:
            # A weak spot can knock the disk off for minutes. Do not retry it now: count it as bad,
            # move on, and let trim and scrape come back to it.
            self.wait_for_disk()
        self.errors += 1
        return None

    def keep(self, pos, data):
        self.store.write(pos, data)
        self.map.mark(pos, len(data), '+')
        self.pending.append((pos, len(data)))

    # --- progress --------------------------------------------------------------------------------
    def save(self):
        """Pieces on disk first, then the map (R4). A failed flush un-marks what it could not keep."""
        try:
            self.store.flush()
            self.pending = []
        except Exception:
            for p, n in self.pending:
                self.map.mark(p, n, '?')
            self.pending = []
            raise
        finally:
            st, no = _PASS_STATE.get(self.passname, ('-', 1))
            self.map.save(self.map_path, self.pos, st, no)
            self.last_save = self.clock()

    def stats(self):
        m, now = self.map, self.clock()
        n = lambda st: sum(s for _, s in self.regions(st))
        return dict(pos=self.pos, pass_=self.passname, rescued=m.total('+'),
                    bad=m.total('-') + m.total('*') + m.total('/'), not_tried=n('?'),
                    errors=self.errors, drops=self.drops, waiting=self.waiting,
                    rate=(m.total('+') - self.start_rescued) / max(now - self.t0, 1))

    def tick(self, force=False):
        self._check_stop()
        now = self.clock()
        if force or now - self.last_show >= SHOW_EVERY:
            s, gb = self.stats(), 1e9
            scope = 'your files: ' if self._domain is not None else ''
            self.log(f'pass {s["pass_"]} at {s["pos"] / gb:7.2f} GB | rescued {s["rescued"] / gb:8.2f} GB | '
                     f'{scope}not tried {s["not_tried"] / gb:8.2f} GB | bad {s["bad"] / 1e6:9.2f} MB | '
                     f'read errors {s["errors"]} | {s["rate"] / 1e6:6.2f} MB/s')
            self.last_show = now
        if force or now - self.last_save >= SAVE_EVERY:
            self.save()

    # --- passes, as in GNU ddrescue ---------------------------------------------------------------
    def copy_pass(self, name, reverse, skipping):
        self.passname = name
        first = name == "1"
        for lo, size in (reversed(self.regions('?')) if reverse else self.regions('?')):
            hi, skip, clean = lo + size, MIN_SKIP, 0
            if first and hi <= self.resume_pos:
                continue
            pos = hi if reverse else max(lo, self.resume_pos if first else lo)
            while (pos > lo) if reverse else (pos < hi):
                start = max(pos - CHUNK, lo) if reverse else pos
                n = (pos - start) if reverse else min(CHUNK, hi - pos)
                self.pos = start
                t = self.clock()
                data = self.read(start, n)
                slow = self.clock() - t > self.slow
                if data:
                    self.keep(start, data)
                    pos = start if reverse else start + len(data)   # a short backward read leaves the rest for pass 3
                else:
                    self.map.mark(start, n, '*')
                    pos = start if reverse else start + n
                if skipping and (slow or not data):
                    jump = min(skip, (pos - lo) if reverse else (hi - pos))
                    pos = pos - jump if reverse else pos + jump
                    skip = min(skip * 2, MAX_SKIP)
                    clean = 0
                elif data:
                    clean += len(data)
                    if clean >= CLEAN_RUN:
                        skip = MIN_SKIP
                self.tick()
        if first:
            self.resume_pos = 0         # later scan rounds and resumes start pass 1 from the top

    def _block(self, pos, n):
        """Read one trim or scrape block. True when it was kept."""
        self.pos = pos
        data = self.read(pos, n)
        if data:
            self.keep(pos, data)
            if len(data) < n:
                self.map.mark(pos + len(data), n - len(data), '-')
        else:
            self.map.mark(pos, n, '-')
        self.tick()
        return bool(data) and len(data) == n

    def trim(self):
        self.passname = "trim"
        for p, s in self.regions('*'):
            lo, hi = p, p + s
            while lo < hi:
                n = min(self.step, hi - lo)
                ok = self._block(lo, n)
                lo += n
                if not ok:
                    break
            while hi > lo:
                n = min(self.step, hi - lo)
                ok = self._block(hi - n, n)
                hi -= n
                if not ok:
                    break
            self.map.mark(lo, hi - lo, '/')
            self.tick()

    def block_pass(self, st, name):
        self.passname = name
        for p, s in self.regions(st):
            for q in range(p, p + s, self.step):
                self._block(q, min(self.step, p + s - q))

    def run(self, passes=PASSES, retries=0):
        """Raises Stopped on stop; a full save drive raises RescueError (never marks the area bad)."""
        real = isinstance(self.src, RawDiskSource)
        if real:
            _keep_awake(True)
        try:
            for name in passes:
                if name == "1":
                    self.copy_pass("1", reverse=False, skipping=True)
                elif name == "2":
                    self.copy_pass("2", reverse=True, skipping=True)
                elif name == "3":
                    self.copy_pass("3", reverse=False, skipping=False)
                elif name == "trim":
                    self.trim()
                elif name == "scrape":
                    self.block_pass('/', "scrape")
            for _ in range(retries):
                self.block_pass('-', "retry")
            self.tick(force=True)
        except DriveFull:
            try:
                self.save()
            except DriveFull:
                pass
            raise RescueError("full", "The save drive is full. Free some space on it, or pick another "
                                      "place, then continue.") from None
        except Stopped:
            try:
                self.save()
            except DriveFull:
                pass
            raise
        finally:
            if real:
                _keep_awake(False)

    def close(self):
        self.src.close()
