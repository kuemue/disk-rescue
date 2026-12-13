# Disk Rescue

A free Windows app that copies your files off a failing hard disk. It reads your most important
folders first. It never writes to the broken disk.

![Disk Rescue, step 4: files are coming back](docs/media/threads/2-rescue.png)

## Before you start: keep the disk safe

- **Do not let Windows fix the disk.** If Windows asks to "scan and fix" the disk, click **Cancel**.
  Do not run `chkdsk`. Fixing writes to the disk and can destroy files.
- **Never save onto the broken disk.** Pick a folder on another, healthy disk. The app blocks a
  folder on the broken disk.
- **Stop if the disk clicks, beeps or does not spin.** Unplug it and take it to a repair shop.

## Download

1. Open the [Releases page](https://github.com/kuemue/disk-rescue/releases).
2. Download `disk-rescue.exe`. There is nothing to install.
3. Optional: check the file. The release lists its SHA-256 (a fingerprint of the file). In
   PowerShell, `Get-FileHash disk-rescue.exe` must show the same code (capital letters do not matter).

You need Windows with Microsoft Edge WebView2 (most PCs have it). If it is missing, the
app shows Microsoft's free download link.

## First start

1. **"Windows protected your PC".** This message comes because the app has no paid code-signing
   certificate. Click **More info**, then **Run anyway**.
2. **"Do you want to allow this app to make changes to your device?"** Click **Yes**. The app needs administrator
   rights to read a disk directly. It still only reads the broken disk.

## How it works: five steps

1. **Pick the broken disk.** The disk Windows runs from is never in the list.
2. **Pick a safe place.** Choose a folder on a healthy disk with room for a full copy.
3. **Tick what matters.** A quick scan lists the folders. Tick the ones you want back first.
4. **Rescue.** Your ticked folders come back first. You can close the window any time. To go on,
   start the app again and pick the same folder: it offers "Continue the last rescue".
5. **Results.** Each folder shows how many files are Saved, Partly saved or Lost. From here you can
   rescue the rest of the disk or look for lost photos.

Your files go into `Disk Rescue - <disk model> <serial number>\Files` inside the folder you picked. A file with gaps
keeps its name plus "(partly saved)". The app sends nothing over the internet.

## Try it with no disk

`disk-rescue.exe --demo` walks all five steps on a made-up disk. It needs no broken disk and no
administrator rights.

## For experts: command line

From an administrator terminal:

```powershell
disk-rescue.exe copy <disk number> <folder>
```

This copies the whole disk, in 1 GB pieces, into `<folder>\Disk Rescue - <disk model> <serial number>`. The disk
number is the one Disk Management shows. Ctrl+C pauses; run the same command again to continue.

## Limits

- Windows only. It reads NTFS, exFAT and FAT32 disks. For other disks (Mac, Linux) it can still copy
  the whole disk piece by piece, but it cannot list the folders.
- The exFAT and FAT32 readers and the photo finder are new. They are tested on test disks, not yet
  on many real broken disks.
- Antivirus programs sometimes flag apps built like this one. Check the SHA-256 above if you are
  unsure.

## Build it yourself

You need Python 3.11 or newer. From the repo folder in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install "pywebview>=5" pytest pyinstaller
.venv\Scripts\python -m pytest -q
.\build.ps1
```

The app is then in `dist\disk-rescue.exe`. To run it from the source code: `python -m disk_rescue --demo`.

## License

MIT. See [LICENSE](LICENSE).
