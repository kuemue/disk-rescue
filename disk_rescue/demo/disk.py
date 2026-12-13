"""The demo disk for --demo (R33): a made-up NTFS disk with planted bad spots. Every name is made up."""
import os
import random

from . import FakeDisk, write_gpt
from .ntfs_image import make_ntfs
from .photo_bytes import photo_bytes

MIB = 1 << 20
BLK = 4096
SIZE = 48 * MIB
OFF = MIB
PART = 40 * MIB
LOST_PHOTO_AT = OFF + PART - 4 * MIB     # free space inside the partition, for "Find lost photos"
IDENT = {"size": SIZE, "serial": "DEMO0001", "model": "Demo Disk"}
INFO = {"name": "Demo Disk (made up)", "size": SIZE, "bus": "USB"}


def _tree():
    r = random.Random(7)
    t = {}
    for i in range(1, 9):
        t[f"Holiday 2023\\Beach\\IMG_{i:04d}.jpg"] = photo_bytes("jpeg", 300_000 + i * 7_000,
                                                                f"2023:08:{i:02d} 10:00:00", seed=i)
    for i in range(1, 5):
        t[f"Holiday 2023\\Hills\\IMG_{20 + i:04d}.jpg"] = photo_bytes("jpeg", 250_000 + i * 5_000,
                                                                    f"2023:08:{10 + i:02d} 15:30:00", seed=20 + i)
    for i in range(1, 7):
        t[f"Wedding\\DSC_{i:04d}.jpg"] = photo_bytes("jpeg", 400_000 + i * 9_000, f"2022:04:16 1{i}:00:00", seed=40 + i)
    t["Documents\\Budget 2024.xlsx"] = r.randbytes(40_000)
    t["Documents\\Letter to the bank.docx"] = r.randbytes(25_000)
    t["Documents\\Recipes.txt"] = b"Kuih lapis: rice flour, coconut milk, sugar.\r\n"
    t["Phone backup\\VID_0001.mp4"] = photo_bytes("mp4", 1_500_000, seed=60)
    t["Phone backup\\VID_0002.mp4"] = photo_bytes("mp4", 1_200_000, seed=61)
    t["Phone backup\\Contacts.vcf"] = r.randbytes(12_000)
    return t


def demo_disk(folder):
    """Writes <folder>\\demo.img (the same bytes every time, so Continue works) and returns the
    FakeDisk: bad = [(start, end)] read errors for FileSource. One photo is partly saved, one video is
    lost, one document has a bad block, and one photo sits in free space for Find lost photos."""
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "demo.img")
    tree = _tree()
    with open(path, "w+b") as f:
        f.truncate(SIZE)
        got = {p: ext for p, (_, ext) in make_ntfs(f, OFF, PART, tree).items()}
        write_gpt(f, [(OFF, PART, "ntfs")])
        f.seek(LOST_PHOTO_AT)
        f.write(photo_bytes("jpeg", 120_000, "2021:12:25 09:00:00", seed=80))

    def block(p, k):
        pos = got[p][0][1] + k * BLK
        return pos, pos + BLK

    bad = [block("Holiday 2023\\Beach\\IMG_0003.jpg", 5), block("Documents\\Budget 2024.xlsx", 2)]
    bad += [(pos, pos + n) for _, pos, n in got["Phone backup\\VID_0002.mp4"]]
    return FakeDisk(path, SIZE, bad, tree)
