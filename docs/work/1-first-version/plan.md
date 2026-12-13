# Plan: disk-rescue first version

Issue: #1. From spec.md (2026-12-13). Accepted by: the owner (spec, 2026-12-13).

Read intent.md and spec.md in this folder first. Requirement numbers (R1 to R36) refer to spec.md.
The proven engine to copy from (rescue.py, filecheck.py, dirindex.py, test_rescue.py and the lessons
file) sits in a private folder. Its path and the privacy banned list are in the session notes folder
(`disk-rescue-build-sources.md`, `disk-rescue-banned.txt`), never in this repo. Read those tools only;
never change them; never copy a personal path, name or folder name out of them.

**Privacy gate (every push).** The repo is public. Before every `git push`, run
`python scripts/privacy_check.py` with `DR_BANNED_LIST` pointing at the banned list; it greps every
tracked file and every commit message on the branch (`git log -p origin/main..HEAD`) and fails on any
hit. Install it once as the local `.git/hooks/pre-push` (hooks are not tracked). Without the variable
the script fails, so a push without the list cannot happen by mistake. For other devices, ci.yml also
runs it with the list from a GitHub Actions secret `DR_BANNED_LIST` (masked in logs). Adding that
secret is a repo setting: ask the owner first; until then the CI step skips with a warning.

## Files that change
All new unless marked.
- `pyproject.toml`: package `disk_rescue`, Python >= 3.11, dependency `pywebview>=5`; dev group `pytest`, `pyinstaller`.
- `.gitignore` (changed): add `dist/`, `build/`, `*.img`, `piece-*.bin`, `.venv/`, `demo-disk/`.
- `disk_rescue/__init__.py`: `__version__ = "0.1.0"`.
- `disk_rescue/__main__.py`: `--demo`, `--demo --tour`, `copy <disk> <folder>` (R34), default opens the
  window (R32, R33). The .exe is built WITHOUT a UAC manifest. Window mode: when
  `shell32.IsUserAnAdmin()` is false, relaunch itself with `ShellExecuteW(None, "runas", exe, args)` and
  exit (the UAC prompt). `--demo` never asks for admin. `copy`: `AttachConsole(ATTACH_PARENT_PROCESS)`
  and reopen `sys.stdout`/`stderr` on `CONOUT$` (the exe has no console of its own); not admin -> print
  "Run this from an administrator terminal" and exit 1. WebView2 check: EdgeUpdate client key
  `{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}` under HKLM (WOW6432Node too) and HKCU, `pv` not empty and
  not `0.0.0.0`; else a message box with Microsoft's WebView2 link. Registers the window `closing`
  event: while a job runs it cancels the close and asks the page to show the Pause dialog (R23).
  Testable without a desktop: `launch_plan(argv, is_admin) -> "window" | "relaunch_admin" | "demo" |
  "copy" | "copy_refused"` and `api.on_closing() -> bool` (False and `status().ask_pause = True` while a
  job runs) are plain functions with unit tests in `test_main.py`; the pywebview wiring around them is
  two lines, covered by the CI `--selftest` run and the owner's USB-stick check. `--selftest` is also
  handled here.
- `disk_rescue/settings.py`: `%LOCALAPPDATA%\disk-rescue\settings.json` (language), read and written
  whole. pywebview's private mode would forget localStorage, so the language lives here (R31).
- `disk_rescue/demo/` (package): fake disk builders used by `--demo` and by the tests (task 2b).
- `scripts/privacy_check.py`: the privacy gate above. `scripts/make_real_vhds.ps1`: CI only (task 11).
- `disk_rescue/store.py`: the copy as 1 GiB pieces + map (R4, R11, R29).
- `disk_rescue/copier.py`: port of rescue.py (R1, R18, R21, R24).
- `disk_rescue/disks.py`: disk list, drive letter to disk, free space, file system name (R2, R3, R7, R12).
- `disk_rescue/partitions.py`: MBR (with extended partitions), GPT, no-table "superfloppy" (R15, R17).
- `disk_rescue/fs_ntfs.py`: port of filecheck.py parsing + dirindex.py (R14, R25).
- `disk_rescue/fs_fat.py`: FAT16, FAT32, exFAT (R14, R15).
- `disk_rescue/files.py`: file state from the map, take-out, results CSV (R22, R25, R26, R27).
- `disk_rescue/photos.py`: photo and video finder (R28).
- `disk_rescue/job.py`: the five steps, `rescue.json`, scan-until-stable loop (R13, R14, R18, R19, R23).
- `disk_rescue/api.py`: bridge for the window.
- `disk_rescue/ui/index.html`, `app.css`, `app.js`, `i18n.js`, `mock.js`: the window (R30, R31).
- `tests/test_*.py`: one test file per module + `test_job.py`, `test_safety.py`, `test_real_fs.py`.
- `disk-rescue.spec`, `build.ps1`: PyInstaller one-file build, no UAC manifest, `console=False` (R32).
- `.github/workflows/ci.yml`, `.github/workflows/release.yml` (R35).
- `README.md` (changed), `docs/screenshot.png` (R36).
- `tests/fixtures/`: three gzipped Windows-made VHDs + manifests (task 1b).
- `docs/media/threads/`: 4 stills (1080 x 1350) and `walkthrough.mp4` for the Threads post (task 13).

## Interfaces (the contract between tasks)
```python
# store.py
class Store:                       # folder = "<save>\Disk Rescue - <model> <serial>\copy"
    PIECE = 1 << 30
    def __init__(self, folder: str, size: int): ...   # creates folder; NTFS -> pieces sparse
    sparse: bool                                       # False on exFAT/FAT32: a touched piece may use the full 1 GiB
    def write(self, pos: int, data: bytes) -> None    # may span two pieces; disk full -> raises DriveFull
    def read(self, pos: int, n: int) -> bytes         # missing piece or unwritten part -> zeros
    def has(self, pos: int, n: int) -> bool           # the piece files really hold [pos, pos+n)
    def flush(self) -> None                           # fsync every open piece
    def join(self, out_path: str) -> None             # one .img (R29); refuses FAT32 targets
    def close(self) -> None
class DriveFull(Exception)
# copier.py (Map is the proven class, unchanged API: mark, regions, total, save, load)
class Source:  open() -> bool; close(); read(pos, n) -> (bytes|None, winerror); size; sector
class RawDiskSource(Source)      # RawDiskSource(path, ident): CreateFileW(GENERIC_READ, share r/w,
                                 # OPEN_EXISTING) only; open() refuses (returns False) unless
                                 # disks.identity(handle) == ident. Every reopen and refind goes through open().
# disks.py: identity(path_or_handle) -> {"size", "serial", "model"}: the ONE source of disk identity.
#   size from the length IOCTL; serial = VendorId + ProductId and SerialNumber from
#   IOCTL_STORAGE_QUERY_PROPERTY, whitespace stripped. rescue.json stores it; open() and Continue
#   compare it. Get-Disk names are for display only, never compared.
class FileSource(Source)         # FileSource(path, size, bad=[(start,end)], drop=[(after_n_reads, n_fails)]);
                                 # opens with 'rb'; open() refuses a file of another size (wrong-disk test)
class Copier:
    def __init__(self, source, store, map_path, *, log, stop: threading.Event, refind=None): ...
    domain: list[tuple[int,int]] | None   # None = whole disk; set any time, rounded out to 4 KiB, merged
    def run(self, passes=("1","2","trim","scrape","3","trim","scrape"), retries=0) -> None
        # raises Stopped on stop; DriveFull -> save map, raise RescueError("The save drive is full...")
        # (never marks the area bad). On start, every '+' area where store.has() is False goes back to '?'.
    def stats(self) -> dict          # pos, pass, rescued, bad, not_tried (inside domain), errors, rate, drops
class RescueError(Exception)     # plain-English message for the window
# fs readers (fs_ntfs.NtfsReader, fs_fat.FatReader, fs_fat.ExfatReader)
class Reader:
    def __init__(self, read, part_offset: int, state_at): ...
        # read(pos,n)->bytes from the store; state_at(pos,n)->dict of map status bytes (as filecheck.states)
    label: str                                # "Partition 1, NTFS, 465 GB"
    cluster: int
    def needs(self) -> list[tuple[int,int]]   # metadata ranges still '?' that it wants next
    def entries(self) -> list[Entry]          # after needs() is empty or the round limit
@dataclass Entry:
    path: str                    # inside the partition, '\'-joined raw names (cleaned only at take-out)
    is_dir: bool
    size: int
    mtime: float | None
    extents: list[tuple[int, int, int]] | None   # (file_offset, disk_pos, length); holes = zeros; None = entry unreadable -> Lost
    resident: bytes | None       # NTFS small files kept inside the record
    valid: int | None            # NTFS initialised size; bytes past it read as zeros
    note: str = ""               # "compressed", "encrypted", "name only (record unreadable)", "broken chain"
# files.py
def file_state(entry, state_at) -> tuple[str, int]          # ("saved"|"partly"|"lost", percent)
def take_out(entries, read, state_at, files_root, label, stop) -> dict   # counts; safe paths (task 6)
def results(entries, state_at, ticked) -> list[dict]        # rows for step 5 and rescue-list.csv
# photos.py
def find_photos(read, state_at, read_areas, owned, out_dir, known: set[tuple[int, str]], stop, progress) -> dict
    # read_areas: '+' ranges; owned: ranges of known files' extents (empty for an unknown disk);
    # known: (size, sha256) of taken-out files; returns {"jpeg": n, "png": n, ..., "years": {2019: n}}
# job.py owns rescue-log.txt (each log line appended + flushed) and the last 200 lines for the window.
# api.status() -> dict, polled once a second:
#   {"step": 1-5, "state": "pick_disk|pick_place|scanning|ticking|rescuing|paused|done|error",
#    "message": str|None, "disk": {"name","size","bus"}, "files_ready": int, "files_total": int,
#    "photos_ready": int, "bytes": {"saved","bad","not_read"}, "time_left_s": int|None, "drops": int,
#    "details": {"pass": str, "pos": int, "speed_mbs": float, "errors": int,
#                "squares": str  # 800 chars: g saved, y retry later, r bad, n not tried, b ticked + reading now},
#    "log": [str], "tree": [...] | None (step 3), "results": [...] | None (step 5)}
# Other api calls: list_disks(), pick_folder(), check_place(path), start_scan(), set_ticks(paths),
#   start_rescue(), pause(), resume(), open_files(), save_list(), rescue_rest(), find_photos(),
#   make_image(), get_language(), set_language(code)
```

## Order of work
Each task ends with its own test file passing (`.venv\Scripts\python -m pytest -q tests\test_<x>.py`)
and a commit `<area>: <what> (#1)`. Never commit `dist/`, images or pieces.

1. **Setup.** `uv venv .venv --python 3.12`, `uv pip install --python .venv pywebview pyinstaller pytest`.
   pyproject, .gitignore, `disk_rescue/__init__.py`, `scripts/privacy_check.py` installed as the local
   pre-push hook. Done: `python -c "import webview"` works and the privacy check passes on the branch.
2. **store.py + copier.py + tests/test_copier.py.** Port rescue.py. Changes, each with a test:
   - output goes to `Store`, not one sparse file; `store.flush()` runs before every map save (R4);
   - `sys.exit` -> `RescueError`; `print` -> `log(line)`; `stop` checked in every loop -> `Stopped`;
   - trim and scrape step = `max(4096, source.sector)`; pass order 1, 2, trim, scrape, 3, then trim and
     scrape again, because pass 3 leaves its failed reads as `*` blocks (R18);
   - drop-off (GONE errors): save, then reopen every 5 s; every 30 s call `refind()` for a new path (R21);
     both go through `open()`, which refuses a disk with another size, serial or model; counts `drops`;
   - resume: `+` areas whose piece data is missing go back to `?`; `DriveFull` stops with a message;
   - `SetThreadExecutionState` only on Windows real-disk runs (R24).
   Port all 5 old tests on `FileSource`. With 4 KiB steps, a planted 512-byte bad spot now leaves its
   whole 4 KiB block marked `-`; expectations round planted ranges out to 4 KiB. New tests: a bad spot
   only pass 3 reaches ends with just its 4 KiB block `-`; stop flag saves and resumes; drop-off then
   reconnect (also via `refind`); a swapped-in source of another size is refused and the copier keeps
   waiting; domain grown mid-run; pieces exist only where data was read; a deleted piece turns its `+`
   back to `?` on resume; a full drive (fake `Store` raising `DriveFull`) stops without marking bad;
   map never claims `+` for unflushed data.
1b. **Real Windows-made test disks, first (burns the two biggest risks early).**
   `scripts/make_real_vhds.ps1` + a `fixtures` job in ci.yml (`workflow_dispatch` and on changes to the
   script). On the admin runner, `diskpart` makes three 64 MB fixed VHDs (NTFS on MBR, exFAT on GPT,
   FAT32 on MBR), copies in a fixed synthetic file set made by the script itself (text files with known
   bytes, a 5 MB file, a long name, a deep folder, a name with Malay and Chinese characters, an empty
   file, a 200-byte file for NTFS resident data, and one fragmented file: fill the volume with 64 KB files,
   delete every second one, then write a 3 MB file; `fsutil file queryextents` records its extent count in
   the manifest and the job fails unless it is 2 or more), writes `manifest.json` (path, size, SHA-256, mtime), detaches, and gzips each VHD. The job
   uploads them; the builder downloads (`gh run download`) and commits them to `tests/fixtures/`
   (expected well under 1 MB each, mostly zeros; check the size before committing). No personal data:
   every byte comes from the script. Done: the job is green and the three `.vhd.gz` + manifests are
   committed. From then on the readers are tested locally, without admin, against real Windows file
   systems. If diskpart fails on the runner, stop and tell the owner before going on (plan B: the owner
   runs the same script once as admin on his PC).
2b. **disk_rescue/demo/ (fake disks).** One package used by `--demo` and every test:
   - `demo/__init__.py`: `FakeDisk(path, size, bad, files)`; `write_mbr(f, parts)`, `write_gpt(f, parts)`
     (parts = `[(start, size, kind)]`); `photo_bytes(kind, size, exif_date=None)` for jpeg, png, mp4, heic;
     `demo_disk(folder) -> FakeDisk` (256 MB NTFS on MBR, made-up folders Holiday 2023, Wedding,
     Documents, Phone backup, with photos and planted bad spots).
   - `demo/ntfs_image.py`: `make_ntfs(f, offset, size, tree, cluster=4096) -> {path: (record, extents)}`:
     boot sector, $MFT with record 0 runs, root (5), folders with $I30 index root, files resident and
     non-resident, fixups. `tree` = `{"Holiday 2023\\beach.jpg": bytes, ...}`; folders implied.
   - `demo/fat_image.py` (written in task 5): `make_fat32(...)`, `make_exfat(...)`, same shape.
   Done: `test_demo.py` builds each disk and checks partition table and boot sector bytes by hand.
3. **partitions.py + test_partitions.py.** MBR types 0x07 (NTFS/exFAT), 0x0B/0x0C (FAT32),
   0x04/0x06/0x0E (FAT16), 0x05/0x0F (extended: walk the EBR chain), 0xEE (GPT). GPT: header LBA 1,
   entries, any type GUID. No table at all but a boot sector at 0: superfloppy. File system by boot
   sector: `NTFS    ` at 3, `EXFAT   ` at 3, `FAT32   ` at 0x52, `FAT16   ` / `FAT12   ` at 0x36 (FAT12 ignored).
4. **fs_ntfs.py + test_ntfs.py.** Port filecheck.py parsing (fixup, runlist, attrs, MFT walk, paths,
   extents, table_ok, resident data, mtime, compressed/encrypted flags) and dirindex.py ($I30 entries
   for unreadable records). Remove `wanted()` and every fixed path. `needs()`: boot sector, then MFT
   record 0, then all MFT runs. Compressed and encrypted files: Entry with a note, never taken out as plain.
5. **fs_fat.py + test_fat.py.** FAT16/FAT32: BPB, FAT 1 (FAT 2 when FAT 1 sector is bad), root dir
   (fixed area on FAT16, cluster chain on FAT32), 8.3 + long names, dates. exFAT: boot sector, FAT,
   directory entry sets 0x85/0xC0/0xC1, NoFatChain flag = contiguous. A broken chain -> extents None.
   Skip `.` and `..` entries, deleted entries (0xE5 / exFAT in-use bit clear) and volume labels; a
   visited-cluster set stops folder loops. `needs()`: boot sector, FAT, then folders level by level.
   Also writes `demo/fat_image.py`. Tests: dot entries, a folder loop, a broken chain, long names.
6. **files.py + test_files.py.** State per Entry from map: Saved / Partly saved / Lost (R25). Take-out
   to `<rescue>\Files\<partition label>\<path>` with `\\?\` long paths, `.part` then rename, missing
   parts as zeros, name + " (partly saved)" before the extension, mtime set (R26). Skips files already
   out with the same size and state. When a file becomes Saved, its old "(partly saved)" copy is deleted.
   Safe paths, each with a test: every name part cleaned (`<>:"/\|?*` and control characters -> `_`,
   trailing dots and spaces cut, `.`/`..`/empty -> `_`, CON PRN AUX NUL COM1-9 LPT1-9 get `_` added);
   two names equal apart from case get " (2)"; the final path must stay inside `Files\` (commonpath
   check, else skipped and logged). `Files\` is a new folder the app made; nothing outside it is written.
   `rescue-list.csv` (utf-8-sig): folder, file, size, result, percent (R27).
7. **photos.py + test_photos.py.** Scan read (`+`) areas minus clusters owned by known files, 1 MiB
   buffers with overlap, `bytes.find` for JPEG `FF D8 FF`, PNG signature, `ftyp` at +4 (MP4, MOV, HEIC).
   JPEG: walk segments to SOS, then scan entropy data for `FF D9` (skip `FF 00`, `FF D0-D7`). PNG: chunks
   to IEND. ISO BMFF: top-level box sizes until a box does not fit. Skip < 20 KB, skip if any byte is not
   `+`, skip size+SHA-256 matches of taken-out files. EXIF DateTimeOriginal by a small TIFF IFD reader.
   Save to `Found photos\<year>\<yyyy-mm-dd>_<n>.<ext>` or `No date\`.
8. **disks.py + test_disks.py.** `powershell -NoProfile -Command "Get-Disk | Select Number,FriendlyName,SerialNumber,Size,BusType,IsSystem,IsBoot,LogicalSectorSize | ConvertTo-Json"`
   and `Get-Partition | Select DiskNumber,DriveLetter`. System or boot disk left out (R2). Save folder:
   drive letter -> disk number, refused when equal to the broken disk (R3); `shutil.disk_usage`;
   `GetVolumeInformationW` for the file system name. Space needed (R12): on NTFS the bytes to read; on
   exFAT/FAT32 every 1 GiB piece the ranges touch, counted whole. Tests feed canned JSON (no real disks).
   Same-disk check for "Continue" (R13): `identity()` matches what `rescue.json` holds, AND the first 64 KiB
   the copy holds from the disk's start equal a fresh read of the disk (covers USB bridges that report
   no serial). test_disks feeds a canned STORAGE_DEVICE_DESCRIPTOR with padded serial and model and
   checks the stored and compared values are equal. The owner's USB-stick check covers a real first open.
9. **job.py + test_job.py.** States: pick_disk, pick_place, scanning, ticking, rescuing, paused, done.
   Scan: up to 10 rounds of (readers' `needs()` -> copier passes 1+2 on those ranges). No reader ->
   whole-disk mode (R17). Rescue: domain = all metadata ranges + ticked files' extents; after each pass,
   take out ready files (R22). Rest: domain None, then take out everything. `rescue.json` written whole
   and swapped in. End-to-end test on a fake NTFS disk and a fake exFAT disk, with planted bad spots:
   scan -> tick one folder -> rescue -> results counts match what the fake disk planted.
10. **api.py, ui/, __main__.py.** Copy the combined mockup's CSS and markup into `ui/`; steps, Details
   switch, disk map from `status().details.squares`, live log, Pause dialog, help screen (R8), language
   switch with all strings in `i18n.js` (en, ms), choice saved through `api.set_language` (settings.py).
   `webview.start(private_mode=False, storage_path=%LOCALAPPDATA%\disk-rescue)`. `mock.js` fakes
   `window.pywebview.api` with made-up numbers (never the mockup's real ones) when the page opens in a
   normal browser. `--demo` uses `demo.demo_disk()`. `--tour` advances the steps on a timer (task 13).
11. **Build.** `disk-rescue.spec` (onefile, no `uac_admin`, `console=False`, `datas` = `disk_rescue/ui/`),
   `build.ps1`. ci.yml on `windows-latest`: install, pytest, build, upload `disk-rescue.exe` artifact.
   `test_real_fs.py` runs everywhere (no admin): it unzips the committed fixtures from task 1b, then
   for each one: partitions.py finds the partition, the reader lists every manifest file with the right
   size and mtime (2 s for FAT), files.py takes them out and the SHA-256 matches. A second pass plants
   bad spots (FileSource `bad`) inside one file and inside the file table and checks the Saved / Partly
   saved / Lost counts. The fake builders in `demo/` stay for the demo and for damage the fixtures
   cannot show (folder loops, broken chains); the real fixtures are the judge of the readers.
   Exe smoke test in ci.yml, after the build: `disk-rescue.exe --selftest` opens the real window on the
   demo disk, the page calls `api.selftest()` (proves WebView2, the `ui/` files packed in the exe and the
   bridge all work), then closes itself; exit code 0 within 60 s, else the job fails.
   `test_safety.py` (R1, R2, R3): RawDiskSource calls CreateFileW with GENERIC_READ only (CreateFileW
   patched to record the flags); a full demo run leaves the source file's SHA-256 unchanged; no module
   opens the source path for writing (static scan for GENERIC_WRITE and write modes on Source paths);
   the system disk is left out; a save folder on the broken disk is refused.
   release.yml on tag `v*`: build, SHA-256, draft release.
12. **README + screenshot.** Plain English per R36. Screenshot: `msedge --headless --screenshot=docs\screenshot.png --window-size=1100,720 file:///.../ui/index.html?demo=step4`.
13. **Threads images and video** (owner request, 2026-12-13, added after the spec; not an R number).
   Made from the real app window on the demo disk, never from the mockup:
   - `python -m disk_rescue --demo --tour` opens the real window at 900 x 1125 (4:5) and walks steps
     1 to 5 on a timer (about 25 s), with the real job running on the fake disk.
   - ffmpeg (already on this PC) records the window by its title: `ffmpeg -f gdigrab -i title="Disk Rescue" -t 28 ...`,
     then scales and pads to 1080 x 1350. Output `docs/media/threads/walkthrough.mp4` (15 to 30 s, H.264, no sound).
   - Four stills at 1080 x 1350 from the same run (`-frames:v 1` at the right moments): `1-tick-folders.png`
     (step 3), `2-rescue.png` (step 4 simple view), `3-details.png` (step 4, Details on: disk map + log),
     `4-results.png` (step 5).
   - Demo folder names are made up (Holiday 2023, Wedding, Documents, Phone backup). Nothing from the owner.
   - The README uses `2-rescue.png` as its screenshot, replacing the headless one in task 12.
   Done: 4 PNGs and 1 MP4 in `docs/media/threads/`, each opened and checked by eye before commit.
   (Marketing media, checked by eye; not part of the build's pass/fail.)
14. **Final privacy sweep** before the PR: `scripts/privacy_check.py` over every commit on the branch,
   plus a look at each image and the video for names. (The same check already runs before every push.)

Task 1b runs right after task 1 (it needs only the script). Task 2b comes right after task 2. Then tasks 3, 5, 7 and 8 touch different files and need only the
interfaces above: they may run in parallel. Tasks 2, 2b, 4, 6, 9, 10 run in order.

## Risks
- Riskiest was: fake-disk builders and readers from the same author. Now the readers are judged by
  real Windows-made NTFS, exFAT and FAT32 fixtures (task 1b), built first so a runner problem shows on day one.
- Changing the proven copier (pieces, 4 KiB, pass order) can break resume. The ported 5 tests plus the
  stop and drop-off tests guard it.
- pywebview in an elevated process: WebView2 needs a writable data folder; set `storage_path` to
  `%LOCALAPPDATA%\disk-rescue`. Relaunch with "runas" keeps the demo free of UAC.
- Wrong disk after a replug or on Continue: guarded by size + serial + model on every open, plus the
  first-64-KiB match on Continue.
- PyInstaller one-file exes can trip antivirus checks (spec concern 2); not fixed in v1.
- Not done on purpose: taking the disk offline, a code-signing certificate, Mac/Linux file systems,
  FAT12, reading compressed or encrypted NTFS files as plain data.

## Proof
- `.venv\Scripts\python -m pytest -q`: every test passes (5 ported copier tests included;
  `test_real_fs.py` skips locally).
- `python scripts/privacy_check.py` passes on every commit of the branch.
- `disk-rescue.exe --demo` opens with no UAC prompt; `disk-rescue.exe copy` from an admin terminal
  prints progress lines.
- CI: unit tests (with the real fixtures) pass; the build job uploads `disk-rescue.exe`; `--selftest` exits 0.
- `python -m disk_rescue --demo`: all five steps in the window on the fake disk; screenshot in README.
- `build.ps1` makes `dist\disk-rescue.exe`; it starts with a UAC prompt.
- Owner check (Claude cannot run as admin): run the .exe on a healthy USB stick, tick one folder,
  rescue, and compare the file count with Explorer. Expected: the same count, all Saved.

## As built
(Hand-over notes and changes from this plan go here.)

### Changes from the plan (session 1, 2026-12-13)
- `disk_rescue/fs_common.py` (new): the `Entry` dataclass plus `is_read`, `not_tried`, `merge`, `gb`, shared
  by both readers and files.py. Readers also have `ok` (boot sector valid), `meta_ranges()` (every metadata
  range, for the rescue domain) and keyword args `number=`, `part_size=` (for the label).
- `FatReader`/`ExfatReader` take `fat_time=time.mktime` (local time); tests pass `calendar.timegm`. The FAT
  demo writer stores UTC times, so the demo shows times shifted by the PC's time zone (fix in task 10 by
  passing `calendar.timegm` for the demo disk).
- `make_ntfs(..., extension=())` keyword: a file's second run sits in an extension record (base + 1).
- `photo_bytes` lives in `disk_rescue/demo/photo_bytes.py`, not `demo/__init__.py`. `demo_disk()` is not
  written yet (task 9 or 10).
- Fixtures workflow is its own file `.github/workflows/fixtures.yml` (push on script change + manual), not a
  job in ci.yml. diskpart worked on the runner, so plan B was not needed.
- The three fixtures are 1.2 to 1.5 MB gzipped each (the plan guessed under 1 MB). NTFS `fragmented.bin`
  has 2 extents, exFAT and FAT32 have 48.
- `disks.run_ps` calls PowerShell by its full path under `%SystemRoot%` (security review: the app runs as admin).
- Known reader limits (marked in code): NTFS record across two MFT runs with clusters under 1 KiB; no MFT
  mirror fallback; FAT16/FAT32 chosen by the 16-bit FAT size field, not the cluster count.

### Hand-over 1 (session 1 stops here, context past 150k)
Done and committed, tests pass: task 1 (setup, privacy hook), 1b (fixtures in `tests/fixtures/`, run
49074309806), 2b (demo MBR/GPT/NTFS builders), 3 (partitions), 4 (fs_ntfs), 5 (fs_fat + fat_image),
7 (photos), 8 (disks). Run all: `.venv\Scripts\python -m pytest -q` (51 tests at hand-over).
Half done: task 2. `disk_rescue/store.py` is written and committed but has NO tests yet. `copier.py` and
`tests/test_copier.py` are not started. Port from the private rescue.py and test_rescue.py (paths in the
session notes, never in the repo). Copier design already chosen: `Copier(source, store, map_path, *, log,
stop, refind=None, wait=5.0, refind_every=30.0, clock=time.monotonic, sleep=time.sleep, slow=5.0)` (clock
and sleep injectable so the drop-off tests do not sleep); `FileSource(path, size, bad, drop)` where
`drop=[(after_n_reads, n_fails)]` means: after that many reads one read returns error 21 and the next
n_fails `open()` calls return False; `refind() -> str | None` gives a new path, the copier tries it through
`open()` and keeps the old path if it is refused; reset pass 1's resume position after the first pass 1 so
later scan rounds do not skip; errors to the window as `RescueError(code, text)`.
First fix (security review on `fs_fat.py`): untrusted boot-sector numbers can make `maxc` and cluster lists
huge on a damaged disk (memory blow-up). Cap `maxc` by the real partition size when `part_size` is known,
reject a volume whose cluster heap runs past its total sectors, and cap a NoFatChain folder at 256 MB; add a
test with a lying boot sector. Same check for `fs_ntfs.py` (MFT size from record 0).
Next: task 2, then 6, 9, 10, 11 (add `tests/test_real_fs.py` on the committed fixtures), 12, 13, 14.
Stops still open: the GitHub secret `DR_BANNED_LIST` (ask the owner); asks before e2e and the adversarial
review.

Blind-spot review: READY, 85%, round 3 (40% -> 70% -> 85%; the fragmented-file check fixed after
round 3). Left below 100: diskpart exFAT/FAT32 on the runner is untried (stop + plan B defined); the NTFS
fake builder is large; `--selftest` on the runner is untried; the real raw-disk path (identity, drop-off,
refind) is proven only by the owner's USB-stick check; the CI privacy step waits for the owner's secret.

### Hand-over 2 (session 2 stops here, context past 150k)
Done and committed, 55 tests pass: the security fix from hand-over 1. FAT/FAT32 refuse a volume bigger than
its partition; exFAT refuses a cluster heap past the volume or a volume past the partition; folders are capped
at 256 MiB (`fs_fat.DIR_MAX`); NTFS drops MFT runs that are negative, empty or off the partition, and stops
when the MFT total passes the partition size. Tests: `test_lying_boot_sector_is_refused`,
`test_huge_folder_entry_is_capped`, `test_mft_run_off_the_partition_is_dropped`,
`test_negative_or_empty_mft_run_is_dropped`.
Half done: task 2. `disk_rescue/copier.py` is written (imports clean) but has NO tests yet. As written:
`Map` (proven API plus `state_at(pos, n)`; `load` raises `RescueError("map", ...)`), `clip`, `Source`,
`FileSource(path, size, bad, drop)`, `RawDiskSource(path, ident)`, `Copier` with the hand-over 1 signature
(`sleep` defaults to `stop.wait`, so a pause during a drop-off wait is instant), `Stopped`,
`RescueError(code, text)`. Map save writes the pieces' flush first; `pending` holds '+' marks since the last
flush, and a `DriveFull` on flush turns them back to '?' before the map is written. The map's
`current_pass` keeps GNU's numbers (`_PASS_STATE`). Copier does not close the source at the end of `run()`
(scan rounds reuse it); call `close()`.
Next: write `tests/test_copier.py` (port the 5 old self-tests on `FileSource` with a small `Store` piece size,
plus the new tests listed in task 2), fix what they find, commit. Then tasks 6, 9, 10, 11, 12, 13, 14.
Stops still open: the GitHub secret `DR_BANNED_LIST` (ask the owner); asks before e2e and the adversarial review.

### Hand-over 3 (session 3 stops here, context past 150k)
Done and committed, 112 tests pass (`.venv\Scripts\python -m pytest -q`, about 10 s):
- Task 2: `tests/test_store.py` (6) and `tests/test_copier.py` (21: the 5 ported runs with 4 KiB rounding,
  plus every new task-2 test). Fixes: resume checks `+` areas piece by piece (one lost piece no longer
  resets a whole region); a failed flush of any kind takes back unflushed `+` marks before the map save.
- Task 6: `disk_rescue/files.py` + `tests/test_files.py`. Signatures: `file_state(entry, state_at)`,
  `take_out(entries, read, state_at, files_root, label, stop, log=print) -> {"saved","partly","lost",
  "skipped","stopped"}`, `results(entries, state_at, ticked=None)`, `save_list(rows, csv_path)`, plus
  `clean_name`, `safe_paths`. CSV result column holds raw words (saved/partly/lost); a cell starting with
  `= + - @` gets a leading quote (security review). A partly saved file is written again when more is read.
- Task 9: `disk_rescue/job.py` + `tests/test_job.py`. `open_disk(path) -> (RawDiskSource, ident)`;
  `Job(*, piece=PIECE, refind=None)` with `set_disk(source, ident, info=None)`, `set_place(save) -> bool`
  (True = continue; `RescueError("other_disk")` on another disk), `start_scan`, `set_ticks(paths)` (paths
  are partition label or label + "\\" + folder), `start_rescue` (resumes when paused), `rescue_rest`,
  `find_photos`, `pause`, `resume` (clears `ask_pause`), `join`, `close`, `status()`. rescue-list.csv is
  written when a rescue ends (no separate Job.save_list). Results rows per ticked folder; limits: saved =
  0 partly and 0 lost, mostly = partly + lost <= 10% of files, else many_lost.
- Task 10 first half: `disk_rescue/ui/` (index.html, app.css, app.js, i18n.js en+ms, mock.js) and
  `tests/test_ui_files.py`. `index.html?demo=step1..step5` works in a normal browser. Values go in as text.
UI to api contract (api.py must match; not all in the plan above): app.js calls status, list_disks,
pick_disk(number) (new), pick_folder, check_place(path) -> {ok, free, needs, same_disk, message},
start_scan, set_ticks(paths), start_rescue, pause, resume, open_files, save_list (returns the path),
rescue_rest, find_photos, make_image, get_language, set_language(code). status().tree nested
{name, path, size, children?}, [] while ticking = whole-disk mode; status().message is an i18n key
(msg_dropped, msg_on_broken_disk, msg_not_writable, msg_photos_running, msg_photos_done,
msg_image_no_room, msg_image_done) or plain text. app.js does not call selftest (add it for --selftest).
Open points for task 10: api.py sets `ask_pause = True` on window close while a job runs (Job never does);
pass `fat_time=calendar.timegm` for the demo disk; write `demo.demo_disk()`; keep-awake runs only inside
the copier (take-out and photo search can let the PC sleep); no test calls `refind`; two names differing
only in case may be numbered differently after "Rescue the rest". Malay text is a first draft.
Next: rest of task 10 (api.py, __main__.py, settings.py, demo_disk, test_main.py), then 11, 12, 13, 14, PR.
Stops still open: the GitHub secret `DR_BANNED_LIST` is NOT set (checked: repo has no secrets); asks before
e2e and the adversarial review.

### Session 4: task 10 second half
Done, 126 tests pass: `api.py` (`Api(*, demo, job, ps, window)`; only public methods reach the page),
`__main__.py` (`launch_plan` also returns `selftest` and `usage`), `settings.py` (`data_dir()`, `language()`,
`set_language()`), `demo/disk.py` (`demo_disk(folder) -> FakeDisk`, NTFS on GPT, so the FAT time-zone point
is gone), `tests/test_main.py`. `job.rescue_folder()` and `job.load_state()` are now shared with api.py.
How it fits: `check_place` only checks (writable, not on the broken disk, free, needs, Continue offered when
`rescue.json` holds this disk); the folder is opened at the first `start_scan`/`start_rescue`. Pause after a
window close closes the window once the map is saved. `make_image` runs on the job's thread (busy check
covers it); new key `msg_image_running` (en, ms). `--selftest`: the page calls `api.selftest(drawn)` 3 s after
load; ran on this PC with exit 0. `copy <number> <folder>` copies the whole disk, Ctrl+C pauses.
Not done: `--tour` (task 13). Next: 11, 12, 13, 14, PR.

### Session 4: task 11
Done, 135 tests pass (about 90 s). `test_real_fs.py` runs everywhere (not skipped locally): the three fixtures
go through the whole job; every manifest file comes out with the right SHA-256, size and time; a second run
plants bad spots (a block in big.bin -> Partly saved, every block of one file that shares no 4 KiB block with
anything else -> Lost) and a third puts one bad block in the file tables. `test_safety.py`: CreateFileW is
called with GENERIC_READ only (copier and disks.identity), a full demo run leaves the disk's SHA-256
unchanged, and the only write modes on the disk side are rescue.map, rescue.json and rescue-log.txt.
Change from the spec (R14), found by test_real_fs: the quick scan runs passes 1, 2, trim and scrape
(`job.SCAN_PASSES`), not only the fast ones. Passes 1 and 2 jump about 1 MB past a bad spot and nothing came
back, so one bad 4 KiB block in the NTFS MFT hid the whole partition. Trim and scrape only touch the table areas.
Found too: Windows adds `System Volume Information\WPSettings.dat` on exFAT and FAT32 (not in the manifests).
Build: `disk-rescue.spec` starts from `scripts/exe_entry.py` (`__main__.py` uses package imports); `build.ps1
[-Python]`; the exe is 12.6 MB, has `asInvoker` (no UAC manifest), `--selftest` exits 0 on this PC, and `copy`
without admin prints the refusal. `--selftest` returns 3 without WebView2 (no message box in CI).
ci.yml (PRs and pushes to non-main branches): privacy check (skips with a warning while the secret is
missing), tests, build, self-test of the exe within 60 s, upload. release.yml: tag v* -> tests, build, SHA-256,
draft release.

### Session 5: task 12
Done: `README.md` rewritten in plain English (R36): what it does, the three safety rules, download and
SHA-256 check, SmartScreen and UAC steps, the five steps, `--demo`, `copy <disk number> <folder>`, limits,
and how to build. Each claim checked against `__main__.py`, `job.py`, `api.py` and `i18n.js`.
`docs/screenshot.png` made with headless Edge from `ui/index.html?demo=step4` (mock.js, made-up numbers,
no folder names on step 4), checked by eye. Task 13 replaces it with `2-rescue.png` from the real window.
Change from the plan: none. Next: 13, 14, PR.

### Session 6: task 13
Done: `python -m disk_rescue --demo --tour` (`disk_rescue/tour.py`, `launch_plan` returns `tour`). The real window
on the demo disk clicks its own buttons on a timer (about 27 s): Next, Choose a folder, tick Holiday 2023 and
Wedding, Start rescue, Details on, results. English and page zoom 1.15 are set by script, not saved.
Media in `docs/media/threads/`: `walkthrough.mp4` (26.7 s, H.264, 1080 x 1350, no sound) and four 1080 x 1350
stills, each checked by eye (right step, readable, no PC name or real path). README now shows `2-rescue.png`;
`docs/screenshot.png` is removed (nothing else used it).
Changes from the plan: the window is 900 x 1032, not 900 x 1125 (a 1920 x 1080 screen cannot show 1125); the
video scales it to 1080 x 1212 and pads to 1080 x 1350. ffmpeg's `title=` capture records a blank white window
(WebView2 draws on the GPU), so the recording grabs the window's screen area (`gdigrab -i desktop` with
offset and size) with the window on top. Api gets `tour_place`: `pick_folder` returns it with no dialog, and
the demo disk is read through `tour.SlowSource` (2 MB/s plus 25 ms a read), only in the tour. The save folder is
a temp folder shown as a free drive letter (`subst`, e.g. `D:\Rescue`), removed when the window closes, so no
user name shows. Stop the recording before the window closes, or the desktop behind it gets recorded.
Follow-up seen: sizes under 0.01 GB show as "0.00 GB" (folder sizes, map square size); an MB unit below 1 GB
would read better, in the media and on small real folders.
Owner approved that fix: `gb()` in app.js shows MB under 1 GB and KB under 1 MB (GB, TB, `gbGib()` and log lines unchanged), and the media was recorded again with ffmpeg's `gfxcapture` (Windows Graphics Capture by the window handle), which records only the window's own pixels; the screen-area capture caught a browser that covered the window.
Next: 14, PR.
