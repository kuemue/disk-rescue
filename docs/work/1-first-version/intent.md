# Intent: disk-rescue first version

Issue: #1. Author: the owner (kuemue), written with Claude. Status: accepted (2026-12-13, with choices 1C and 2B).

## Problem
A hard disk starts to fail. It clicks, drops off the PC, or Windows says "you need to format it".
The photos and documents on it have no other copy. Today the owner of that disk has three choices:

1. Pay a data recovery shop, often hundreds or thousands of ringgit.
2. Use a free expert tool such as GNU ddrescue. It runs on Linux, with commands, and a stranger
   cannot use it.
3. Copy files in Windows Explorer. Explorer stops at the first bad spot, and every retry wears the
   disk down more.

Our owner had this problem on 2026-12-11 with a 1 TB USB disk. He saved 206 of 216 GB of his own
files with tools that Claude wrote for him. Those tools work, but only with commands and an expert
beside him. Most people who lose a disk have neither.

## Proposed outcome
A free Windows app that a non-technical person downloads as one file, runs, and follows in five
steps. It copies their important folders off the failing disk first, and it never writes to that disk.
The check: a person who has never used a command line rescues the folders they tick on a test disk,
and sees a plain list of what was saved, partly saved and lost.

The five steps (design approved: the combined mockup):

1. Pick the broken disk. The app only reads it.
2. Pick a safe place. The app blocks saving onto the broken disk and checks free space.
3. A quick scan reads the disk's file table. The person ticks the folders that matter.
   If the table is unreadable, the app copies the whole disk.
4. Rescue. A simple view shows files ready and time left. A "Details" switch shows the disk map,
   pass, speed, errors and a live log. The person can pause or close any time and continue later.
5. Results per folder: Saved, Partly saved, Lost. Buttons: open the files, save the list,
   rescue the rest of the disk, find lost photos.

## Affected users and systems
- Strangers on Threads who have a failing disk and a Windows PC. They are not technical.
- The owner, who shares the app and answers questions about it.
- No kuemue system. The app runs alone on the person's PC and sends nothing over the internet.

## Constraints
- Never write to the broken disk. Never let the person save onto it.
- The app needs administrator rights to read a disk directly. Windows asks once, at the start.
- Free, open source, MIT license, public repo `kuemue/disk-rescue`.
- Nothing personal in the repo: not the owner's files, not his disk image, not any name or folder
  from his own rescue. Tests use a fake disk.
- Windows only. A website cannot read a raw disk, so the app is a Windows program in Python packed
  into one .exe. This is an approved exception to the default Next.js stack.
- Reuse the engine proven on the owner's disk (the ddrescue-style copier, the NTFS file table reader,
  the lost-name finder and their 5 self-tests). Copy it, strip anything personal, keep the tests passing.
- English and Malay in the app (owner choice, 2026-12-13).
- Any healthy save drive works: NTFS, exFAT or FAT32 (owner choice 1C, 2026-12-13). The app saves
  the disk copy in 1 GB pieces, and only the parts it reads use space.
- Folder ticks work for broken disks in NTFS, exFAT and FAT32 (owner choice 2B, 2026-12-13).
  Mockup: https://claude.ai/artifact/G3hzt3VzKCKh9UqqUgEeuS

## Out of scope
- Mac and Linux.
- Repairing the disk, or fixing the file system on it.
- Phones, memory cards in cameras, and RAID sets.
- Reading the folder tree of Mac and Linux disks (APFS, HFS+, ext4). For those the app copies the
  whole disk and the photo finder looks through the copy.
- A disk that Windows cannot see. Step 1 shows a help screen instead: other port, other cable,
  wait, and "stop and take it to a repair shop" when the disk clicks.
- A paid version, accounts, or any online service.

## Open questions
- The .exe has no code-signing certificate, so Windows shows "Windows protected your PC" on first run.
  A certificate costs money every year. The README explains "More info, Run anyway" for now.
- Where the owner shares the download: a GitHub release page is the plan. The owner decides when to
  publish it.
