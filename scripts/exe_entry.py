"""Entry point for the PyInstaller .exe: disk_rescue/__main__.py uses package imports, so it cannot be
the script PyInstaller starts."""
import sys

from disk_rescue.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
