# Spec: disk-rescue first version

Issue: #1. From intent.md (2026-12-13, accepted with choices 1C and 2B). Status: accepted (2026-12-13).

Design: combined mockup https://claude.ai/artifact/XJhoLKzZcA7KKEfP8sFu8R (five steps, Details
switch) and drive choices https://claude.ai/artifact/G3hzt3VzKCKh9UqqUgEeuS (1C pieces on any
drive, 2B folders for exFAT and FAT32, help screen for a missing disk).

## Areas of concern
1. **Default stack rule vs a desktop app.** The owner's default stack is Next.js, TypeScript,
   Supabase, Railway and Vitest. A website cannot read a raw disk, so the owner approved Python in
   one .exe. Tests use pytest in place of Vitest. No database, login or hosting. Decided: owner.
2. **Antivirus false alarms.** PyInstaller one-file programs sometimes trip antivirus checks, and
   the .exe has no signing certificate, so Windows SmartScreen warns on first run. Version 1 ships
   with README steps ("More info, Run anyway") and the SHA-256 of each release. A certificate, or a
   report to Microsoft for a false alarm, is a later owner decision (money).
3. **Windows may write to the broken disk by itself.** When a damaged disk is plugged in, Windows can
   offer "Scan and fix" (chkdsk), and chkdsk writes. The app never writes, but it cannot stop Windows.
   Version 1: step 1 warns "If Windows asks to scan and fix this disk, click Cancel." Taking the disk
   offline from inside the app is left for later, because it changes a Windows setting.
4. **Changes to the proven engine.** Trim and scrape move from 512-byte to 4 KiB steps, pass 3 moves
   last, and the copy goes into 1 GB pieces. The lessons file asked for the first two. Each change
   gets a test, and the 5 old self-tests keep passing.
5. **New code with no real-disk proof.** The photo finder and the exFAT and FAT readers are new.
   They are tested only on fake disks in version 1. The README says so.
6. **Malay wording.** Claude drafts the Malay text. The owner checks it before the release.
7. **Privacy.** The mockup's sample numbers come from the owner's own rescue. Screenshots, tests and
   the demo use made-up folder names (Holiday 2023, Wedding, Documents) and fake data.
8. **Size of the slice.** Choices 1C and 2B and the photo finder make this a large slice. The build
   order (plan.md) puts the proven engine and NTFS first, so a part-built branch is still useful.

## Requirements
### Safety
- R1. The app opens the broken disk with read access only (`GENERIC_READ`). No code path writes to it.
- R2. The Windows system disk (the one Windows runs from) is not offered in step 1.
- R3. Step 2 refuses a save folder on the broken disk, with a plain message.
- R4. The app writes a piece of the copy to disk before the map file says that piece is saved.
- R5. The app sends nothing over the internet. No telemetry, no update check.
- R6. The repo, tests and screenshots hold no personal data.

### Step 1: pick the broken disk
- R7. The list shows each disk with its name, size in GB (and GiB), and how it connects (USB, SATA).
- R8. When no disk other than the system disk is found, the help screen shows: other USB port, other
  cable, wait 2 minutes, and "clicks, beeps or does not spin: stop and take it to a repair shop".
  A "Look again" button lists the disks again.
- R9. A line says the app only reads the disk, and warns to click Cancel if Windows offers to scan and fix it.

### Step 2: pick a safe place
- R10. The person picks a folder with the Windows folder picker.
- R11. NTFS, exFAT and FAT32 drives all work. The copy goes into 1 GB pieces, so FAT32's 4 GB file
  limit never applies. A piece file exists only once the app reads data that falls inside it.
- R12. The screen shows free space and "needs up to <broken disk size>". With less free space than the
  ticked folders need, Next is blocked with a plain message. With less than the full disk, a note says
  the rest of the disk may not fit later.
- R13. If the folder already holds a rescue of the same disk (same serial number and size), the app
  offers "Continue the last rescue" and goes straight to step 4.

### Step 3: quick scan, then tick
- R14. The quick scan reads only the partition table and the file table areas (NTFS MFT, exFAT and FAT
  directories and FAT tables). It uses fast passes that skip bad spots, and grows its reading list as
  each level of folders is found.
- R15. Partition tables: MBR and GPT. Every NTFS, exFAT, FAT32 and FAT16 partition shows as a top
  folder ("Partition 1, NTFS, 465 GB").
- R16. The tick list shows folders with their total size. Ticking a folder ticks what is inside it.
  The total of the ticks is shown.
- R17. When no partition can be read (Mac or Linux disk, wiped table, unreadable file table), the
  screen says so in plain words and offers "Copy the whole disk".

### Step 4: rescue
- R18. The copier reads the file table areas first, then the ticked files' data, then (only after
  "Rescue the rest") everything else. Passes in order: 1 forward with skips, 2 backward with skips,
  trim, scrape (4 KiB steps), 3 forward without skips.
- R19. Simple view: "N of M files ready", a meter (Saved, Bad, Not read yet) in GB, time left (shown
  as "working it out" until the speed is steady for 5 minutes), photos ready, times the disk dropped off.
- R20. Details switch: disk map (each square = disk size / 800), pass, speed, read errors, live log
  (last 200 lines). The full log is also saved as `rescue-log.txt` in the rescue folder.
- R21. When the disk drops off, the app saves its map, shows "The disk dropped off. Waiting for it to
  come back", and tries again every 5 seconds. Every 30 seconds it looks for the same disk by serial
  number and size, because Windows can give a replugged disk a new number.
- R22. Ready files are taken out to `<rescue folder>\Files\` after each pass, so "Open ready files" works mid-rescue.
- R23. Pause asks first, stops at the next safe point, and saves. Closing the window does the same.
  Starting the app again on the same folder continues (R13).
- R24. The PC does not go to sleep while a rescue runs.

### Step 5: results
- R25. A table per ticked top folder: Saved, Partly saved, Lost counts and a state (Saved, Mostly
  saved, Many lost). Saved = every byte read. Partly saved = some bytes read; missing parts are zeros
  and the name gets " (partly saved)" before the extension. Lost = no bytes read, or the file table
  entry itself is unreadable. Names known only from a folder index (NTFS) count as Lost.
- R26. Files keep their folder path and their last-changed date.
- R27. Buttons: Open saved files (Explorer on `Files\`), Save this list (`rescue-list.csv`: folder,
  file, size, result, percent saved), Rescue the rest of the disk, Find lost photos.
- R28. Find lost photos looks through read areas that no known file owns (on an unknown disk, all read
  areas). It finds JPEG, PNG, HEIC, MP4 and MOV by their own structure, skips files under 20 KB and
  exact copies of files already taken out, reads the photo date from EXIF, and saves to
  `Found photos\<year>\` or `Found photos\No date\`.
- R29. A Details link "Make one image file" joins the pieces into one `.img` for expert tools, when
  the save drive is NTFS or exFAT and has room.

### Window, language, packaging
- R30. The window looks like the combined mockup: steps on the left, a Details switch, light Windows look.
- R31. English and Malay, switched from the title bar. The choice is remembered.
- R32. One file `disk-rescue.exe`. Windows asks for administrator rights at start (UAC). Without
  Edge WebView2, the app shows a message with Microsoft's download link.
- R33. `disk-rescue.exe --demo` walks all five steps on a fake disk, without administrator rights.
- R34. An expert command line stays: `disk-rescue.exe copy <disk> <folder>` runs the copier alone.
- R35. GitHub Actions runs the tests and builds the .exe on every PR. A tag `v*` makes a draft release
  with the .exe and its SHA-256. The owner publishes it.
- R36. The README, in plain English: what it does, download, the SmartScreen steps, the safety warnings
  (do not run chkdsk, do not write to the disk, stop if it clicks), a screenshot from the demo, and the
  limits (Windows only, new parts tested on fake disks).

## Design
### Files
```
disk_rescue/
  __main__.py    entry: demo / copy / window; admin and WebView2 checks
  copier.py      from the proven rescue.py: Map, Source, passes, drop-off wait; stop flag; log callback
  store.py       new: the copy as 1 GB pieces + GNU ddrescue map; read/write by disk position; join
  disks.py       list disks and drive letters (PowerShell Get-Disk / Get-Partition as JSON), free space
  partitions.py  MBR + GPT
  fs_ntfs.py     from filecheck.py + dirindex.py: MFT records, folder tree, file ranges, lost names
  fs_fat.py      new: FAT16, FAT32 and exFAT directories and cluster chains
  files.py       per-file state from the map, take-out, results list
  photos.py      new: photo and video finder
  job.py         the five steps on a worker thread; rescue.json state; the scan-until-stable loop
  api.py         thin bridge for the window; the page asks api.status() once a second
  ui/            index.html, app.css, app.js, i18n.js (en, ms)
tests/           fake_disk.py builds NTFS, FAT32 and exFAT disks with MBR or GPT, folders, files,
                 photos and planted bad spots; one test file per module, plus test_job.py end to end
build.ps1, disk-rescue.spec, pyproject.toml, .github/workflows/ci.yml, release.yml, README.md
```

### How the pieces fit
- **One reading model.** Each file system reader works on the store and says which disk ranges it
  still needs. The job loop asks the copier to read those ranges with fast passes, then asks the
  reader again, until nothing new is needed or 10 rounds pass. This covers NTFS (boot sector, MFT
  record 0, the whole MFT) and FAT (boot sector, FAT table, then each level of folders).
- **Store.** Pieces live in `<save folder>\Disk Rescue - <model> <serial>\copy\piece-00000.bin`.
  On NTFS the pieces are sparse. A missing piece reads as zeros. The map uses GNU ddrescue's format
  with whole-disk positions, so it stays readable by expert tools.
- **State.** `rescue.json` in the same folder: app version, disk model, serial, size, mode
  (folders or whole disk), ticked folders, step. Written whole and swapped in, like the map.
- **Window.** pywebview opens `ui/index.html`. The page calls Python through `api.py`. Long work
  runs on one worker thread; the page polls `status()` every second for numbers and log lines.
- **Demo.** `--demo` builds a 256 MB fake NTFS disk with planted bad spots in a temp folder and uses a
  fake disk list. Screenshots for the README come from it.

### Engine carried over (copied, personal paths removed)
- `rescue.py` -> `copier.py`: Map, Source, passes, trim, scrape, drop-off wait, `--domain` logic.
- `filecheck.py` -> `fs_ntfs.py` + `files.py`: the hard-coded wanted-folder test is gone; the ticks
  replace it. MBR-only partition finding moves to `partitions.py` with GPT added.
- `dirindex.py` -> `fs_ntfs.py`: names from folder indexes for unreadable records.
- `test_rescue.py` -> `tests/test_copier.py`: the 5 tests, on an in-memory fake source.

## Rules applied
- Owner CLAUDE.md: every change through a PR, Claude never merges; no giant files (split by area);
  input checks at the edges (disk paths, save folder, map and state files); tests run on every PR;
  plain words in the app and README; customer privacy (no personal data anywhere).
- Default stack: replaced by Python + pywebview + pytest, approved (concern 1).
- Proven-engine lessons (NOTES section 5): admin needed, disk drops off, 4 KiB reads, GB vs GiB,
  never write to the source.
- The repo has no CLAUDE.md or REVIEW.md yet. `/sdlc-setup` can add them in a later slice.

## Open questions carried from intent.md
- Code-signing certificate: carried, owner decides after version 1 (concern 2).
- Where to share the download: a GitHub release, made as a draft by the tag workflow. The owner
  publishes it and posts the link on Threads.
