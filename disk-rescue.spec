# PyInstaller build of disk-rescue.exe (R32): one file, no console window, and NO UAC manifest.
# The window relaunches itself as admin ("runas"), so --demo and --selftest never ask for admin.
# Build with build.ps1.

a = Analysis(
    ["scripts/exe_entry.py"],
    pathex=["."],
    datas=[("disk_rescue/ui", "disk_rescue/ui")],
    excludes=["pytest", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="disk-rescue",
    console=False,
    uac_admin=False,
    upx=False,
)
