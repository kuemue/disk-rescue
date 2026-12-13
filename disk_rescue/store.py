"""The rescue copy, kept as 1 GiB piece files so any save drive works (FAT32 has a 4 GiB file limit).

A piece file exists only once data inside it was read. A missing piece, or a part past a piece's end,
reads back as zeros. On NTFS the pieces are sparse, so unread parts inside a piece use no space.
"""
import ctypes
import errno
import os
import sys

PIECE = 1 << 30
DISK_FULL = {112, 39}   # ERROR_DISK_FULL, ERROR_HANDLE_DISK_FULL


class DriveFull(Exception):
    pass


def _volume(folder):
    """(file system name, supports sparse files) for the drive that holds folder."""
    if sys.platform != "win32":
        return "", False
    root = os.path.splitdrive(os.path.abspath(folder))[0] + "\\"
    name = ctypes.create_unicode_buffer(64)
    flags = ctypes.c_ulong(0)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, ctypes.byref(flags), name, 64)
    return (name.value, bool(flags.value & 0x40)) if ok else ("", False)


def _make_sparse(f):
    import msvcrt
    from ctypes import wintypes
    out = wintypes.DWORD(0)
    h = msvcrt.get_osfhandle(f.fileno())
    return bool(ctypes.windll.kernel32.DeviceIoControl(wintypes.HANDLE(h), 0x900C4, None, 0, None, 0,
                                                       ctypes.byref(out), None))


def _set_size(f, size):
    """Extend a file without writing the gap (f.truncate on Windows writes zeros into a sparse file)."""
    if sys.platform != "win32":
        f.truncate(size)
        return
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    h = wintypes.HANDLE(msvcrt.get_osfhandle(f.fileno()))
    if not (k32.SetFilePointerEx(h, ctypes.c_longlong(size), None, 0) and k32.SetEndOfFile(h)):
        raise OSError("Cannot size the image file")


def _full(e):
    return getattr(e, "winerror", None) in DISK_FULL or e.errno == errno.ENOSPC


class Store:
    PIECE = PIECE

    def __init__(self, folder, size, piece=PIECE):
        self.folder, self.size, self.piece = folder, size, piece
        os.makedirs(folder, exist_ok=True)
        self.fs, self.sparse = _volume(folder)
        self.open_files = {}

    def path(self, i):
        return os.path.join(self.folder, f"piece-{i:05d}.bin")

    def _parts(self, pos, n):
        end = min(pos + n, self.size)
        while pos < end:
            i, off = divmod(pos, self.piece)
            take = min(self.piece - off, end - pos)
            yield i, off, take
            pos += take

    def _file(self, i, create):
        f = self.open_files.get(i)
        if f is None:
            p = self.path(i)
            if not os.path.exists(p):
                if not create:
                    return None
                with open(p, "wb") as nf:
                    if self.sparse:
                        _make_sparse(nf)
            f = self.open_files[i] = open(p, "r+b")
        return f

    def write(self, pos, data):
        mv, k = memoryview(data), 0
        try:
            for i, off, take in self._parts(pos, len(data)):
                f = self._file(i, True)
                f.seek(off)
                f.write(mv[k:k + take])
                k += take
        except OSError as e:
            if _full(e):
                raise DriveFull(str(e)) from e
            raise

    def read(self, pos, n):
        out = bytearray()
        for i, off, take in self._parts(pos, n):
            f = self._file(i, False)
            got = b""
            if f is not None:
                f.seek(off)
                got = f.read(take)
            out += got + bytes(take - len(got))
        return bytes(out)

    def has(self, pos, n):
        """True when the piece files really reach over [pos, pos+n) (a deleted piece makes this False)."""
        for i, off, take in self._parts(pos, n):
            p = self.path(i)
            if i in self.open_files:
                self.open_files[i].flush()
            if not os.path.exists(p) or os.path.getsize(p) < off + take:
                return False
        return True

    def flush(self):
        try:
            for f in self.open_files.values():
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            if _full(e):
                raise DriveFull(str(e)) from e
            raise

    def join(self, out_path):
        """One .img file for expert tools (R29). Refuses FAT32, which cannot hold a file over 4 GiB."""
        fs, sparse = _volume(out_path if os.path.isdir(out_path) else os.path.dirname(os.path.abspath(out_path)))
        if fs.upper().startswith("FAT") and self.size >= 4 << 30:
            raise ValueError("fat32")
        self.flush()
        with open(out_path, "wb") as out:
            if sparse:
                _make_sparse(out)
            for i in range((self.size + self.piece - 1) // self.piece):
                p = self.path(i)
                if not os.path.exists(p):
                    continue
                out.seek(i * self.piece)
                with open(p, "rb") as f:
                    while True:
                        b = f.read(8 << 20)
                        if not b:
                            break
                        out.write(b)
            out.flush()
            _set_size(out, self.size)

    def close(self):
        for f in self.open_files.values():
            try:
                f.close()
            except OSError:
                pass
        self.open_files.clear()
