import errno
import os

import pytest

from disk_rescue.store import DriveFull, Store

P = 4 << 20             # small pieces so tests cross piece edges
SIZE = 10 * P + 4096    # last piece is short


def pieces(folder):
    return sorted(f for f in os.listdir(folder) if f.startswith("piece-"))


def test_write_spans_two_pieces_and_reads_back(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    data = os.urandom(8192)
    s.write(P - 4096, data)
    assert s.read(P - 4096, 8192) == data
    assert pieces(s.folder) == ["piece-00000.bin", "piece-00001.bin"]
    s.close()
    s = Store(s.folder, SIZE, piece=P)          # reopened: same bytes from disk
    assert s.read(P - 4096, 8192) == data
    s.close()


def test_missing_and_unwritten_parts_read_as_zeros(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    assert s.read(0, 8192) == bytes(8192)
    s.write(3 * P + 100, b"abc")
    got = s.read(3 * P, 4096)
    assert got[100:103] == b"abc" and got.count(0) == 4093
    assert s.read(5 * P, 4096) == bytes(4096)   # piece 5 was never touched
    assert s.read(SIZE - 10, 100) == bytes(10)  # clipped at the disk end
    assert pieces(s.folder) == ["piece-00003.bin"]
    s.close()


def test_has(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    s.write(P - 4096, os.urandom(8192))
    assert s.has(P - 4096, 8192)
    assert not s.has(P - 4096, 8192 + 1)        # past what piece 1 holds
    assert not s.has(2 * P, 4096)
    s.close()
    os.remove(os.path.join(s.folder, "piece-00001.bin"))
    s = Store(s.folder, SIZE, piece=P)
    assert s.has(P - 4096, 4096) and not s.has(P - 4096, 8192)
    s.close()


def test_flush_writes_to_disk(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    data = os.urandom(4096)
    s.write(P, data)
    s.flush()
    with open(s.path(1), "rb") as f:            # another handle sees the bytes
        assert f.read() == data
    s.close()


def test_join_makes_one_image(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    a, b = os.urandom(5000), os.urandom(4096)
    s.write(P - 1000, a)
    s.write(SIZE - 4096, b)
    out = str(tmp_path / "disk.img")
    s.join(out)
    img = open(out, "rb").read()
    assert len(img) == SIZE
    want = bytearray(SIZE)
    want[P - 1000:P + 4000] = a
    want[SIZE - 4096:] = b
    assert img == want
    s.close()


class _FullFile:
    def seek(self, n):
        pass

    def write(self, b):
        raise OSError(errno.ENOSPC, "No space left on device")

    def flush(self):
        raise OSError(errno.ENOSPC, "No space left on device")

    def fileno(self):
        return -1

    def close(self):
        pass


def test_full_drive_raises_drive_full(tmp_path):
    s = Store(str(tmp_path / "copy"), SIZE, piece=P)
    s.open_files[0] = _FullFile()
    with pytest.raises(DriveFull):
        s.write(0, b"x" * 10)
    with pytest.raises(DriveFull):
        s.flush()
    s.open_files[0] = _FullFile()
    s.open_files[0].write = lambda b: (_ for _ in ()).throw(OSError(errno.EACCES, "denied"))
    with pytest.raises(OSError) as e:           # other errors are not a full drive
        s.write(0, b"x")
    assert not isinstance(e.value, DriveFull)
    s.open_files.clear()
