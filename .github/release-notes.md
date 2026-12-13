A free Windows app that copies your files off a failing hard disk. It reads your most important folders first. It never writes to the broken disk.

## Before you start: keep the disk safe

- **Do not let Windows fix the disk.** If Windows asks to "scan and fix" the disk, click **Cancel**. Do not run `chkdsk`.
- **Never save onto the broken disk.** Pick a folder on another, healthy disk.
- **Stop if the disk clicks, beeps or does not spin.** Unplug it and take it to a repair shop.

## How to start

1. **Download `disk-rescue.exe`** below. There is nothing to install. If your browser says the file "isn't commonly downloaded", click **Keep**.
2. **Double-click it.** Windows shows "Windows protected your PC", because the app has no paid code-signing certificate. Click **More info**, then **Run anyway**.
3. **"Do you want to allow this app to make changes to your device?"** Click **Yes**. The app needs administrator rights to read a disk directly. It still only reads the broken disk.
4. **The app opens at step 1, "Pick the broken disk".** Follow the five steps on the screen.

Works on Windows 10 and 11. To try it with no broken disk, run `disk-rescue.exe --demo` from a terminal.

More help: [README](https://github.com/kuemue/disk-rescue#readme)

## Check your download (optional)

SHA-256 of disk-rescue.exe: {SHA256}

In PowerShell, `Get-FileHash disk-rescue.exe` must show the same code (capital letters do not matter).

The other files are for checking and for developers. You only need `disk-rescue.exe`.
