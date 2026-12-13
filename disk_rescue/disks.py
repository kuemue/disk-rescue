"""Disk listing, placement checks and disk identity. Read-only: never opens a disk for writing."""
import ctypes
import json
import os
import shutil
import struct
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 1
FILE_SHARE_WRITE = 2
OPEN_EXISTING = 3
IOCTL_DISK_GET_LENGTH_INFO = 0x7405C
IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400

_BUS = {7: "USB", 11: "SATA", 17: "NVMe", 8: "RAID", 3: "ATA", 10: "SAS", 12: "SD"}


def run_ps(command):
    flags = CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(
        # Full path: the app runs as admin, so a powershell.exe planted next to it must never run.
        [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                      "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, creationflags=flags, timeout=60,
    ).stdout


def _json_list(text):
    text = (text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def _bus_text(v):
    if isinstance(v, int) and not isinstance(v, bool):
        return _BUS.get(v, str(v))
    s = str(v if v is not None else "").strip()
    if s.isdigit():
        return _BUS.get(int(s), s)
    return s


def list_disks(ps=run_ps):
    out = ps("Get-Disk | Select-Object Number,FriendlyName,SerialNumber,Size,BusType,"
             "IsSystem,IsBoot,LogicalSectorSize | ConvertTo-Json")
    disks = []
    for d in _json_list(out):
        if d.get("IsSystem") or d.get("IsBoot"):
            continue
        n = int(d["Number"])
        disks.append({
            "number": n,
            "name": str(d.get("FriendlyName") or "").strip(),
            "serial": str(d.get("SerialNumber") or "").strip(),
            "size": int(d.get("Size") or 0),
            "bus": _bus_text(d.get("BusType")),
            "sector": int(d.get("LogicalSectorSize") or 512),
            "path": r"\\.\PhysicalDrive%d" % n,
        })
    return sorted(disks, key=lambda x: x["number"])


def drive_disk(folder, ps=run_ps):
    drive = os.path.splitdrive(str(folder))[0]
    if len(drive) != 2 or drive[1] != ":":
        return None
    letter = drive[0].upper()
    out = ps("Get-Partition | Select-Object DiskNumber,DriveLetter | ConvertTo-Json")
    for p in _json_list(out):
        dl = p.get("DriveLetter")
        if isinstance(dl, int) and not isinstance(dl, bool):
            dl = chr(dl) if dl else ""
        dl = str(dl or "").strip().upper()
        if dl == letter and p.get("DiskNumber") is not None:
            return int(p["DiskNumber"])
    return None


def fs_name(folder):
    try:
        root = os.path.splitdrive(str(folder))[0] + "\\"
        buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            root, None, 0, None, None, None, buf, 64)
        return buf.value if ok else ""
    except Exception:
        return ""


def free_space(folder):
    return shutil.disk_usage(folder).free


def space_needed(ranges, fs, piece=1 << 30):
    if str(fs).upper() == "NTFS":
        return sum(int(l) for _s, l in ranges)
    idx = set()
    for s, l in ranges:
        if l <= 0:
            continue
        idx.update(range(s // piece, (s + l - 1) // piece + 1))
    return len(idx) * piece


def check_place(folder, disk_number, need, full_size, ps=run_ps, fs=None, free=None):
    res = {"ok": False, "code": "", "free": 0, "need": need, "full": full_size, "fs": ""}
    if not os.path.isdir(str(folder)):
        res["code"] = "not_found"
        return res
    res["fs"] = fs if fs is not None else fs_name(folder)
    res["free"] = free if free is not None else free_space(folder)
    if drive_disk(folder, ps=ps) == disk_number and disk_number is not None:
        res["code"] = "same_disk"
    elif res["free"] < need:
        res["code"] = "no_space"
    elif res["free"] < full_size:
        res["ok"] = True
        res["code"] = "tight"
    else:
        res["ok"] = True
        res["code"] = "ok"
    return res


def _cstr(buf, off):
    if off <= 0 or off >= len(buf):
        return ""
    end = buf.find(b"\x00", off)
    if end < 0:
        end = len(buf)
    return buf[off:end].decode("ascii", "replace")


def parse_descriptor(buf):
    if len(buf) < 28:
        return "", ""
    vendor_o, product_o, _rev, serial_o = struct.unpack_from("<IIII", buf, 12)
    model = (_cstr(buf, vendor_o).strip() + " " + _cstr(buf, product_o).strip()).strip()
    serial = "".join(_cstr(buf, serial_o).split())
    return model, serial


def identity(path_or_handle):
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    ctypes.c_void_p]
    k32.GetFileSizeEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_longlong)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    own = isinstance(path_or_handle, str)
    if own:
        h = k32.CreateFileW(path_or_handle, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                            None, OPEN_EXISTING, 0, None)
        if h in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        h = path_or_handle
    try:
        size = 0
        got = wintypes.DWORD(0)
        out8 = ctypes.create_string_buffer(8)
        if k32.DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, None, 0, out8, 8,
                               ctypes.byref(got), None):
            size = struct.unpack("<q", out8.raw)[0]
        else:
            sz = ctypes.c_longlong(0)
            if k32.GetFileSizeEx(h, ctypes.byref(sz)):
                size = sz.value
        model = serial = ""
        query = ctypes.create_string_buffer(struct.pack("<IIB3x", 0, 0, 0), 12)
        out = ctypes.create_string_buffer(1024)
        if k32.DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, query, 12, out, 1024,
                               ctypes.byref(got), None):
            try:
                model, serial = parse_descriptor(out.raw[:max(got.value, 0) or 1024])
            except Exception:
                model = serial = ""
        return {"size": int(size), "serial": serial, "model": model}
    finally:
        if own:
            k32.CloseHandle(h)


def same_disk(saved, now):
    return all(saved.get(k) == now.get(k) for k in ("size", "serial", "model"))


def gib_text(n):
    def f(x):
        return "%d" % round(x) if x >= 100 else "%.1f" % x
    return "%s GB (%s GiB)" % (f(n / 1e9), f(n / 2**30))
