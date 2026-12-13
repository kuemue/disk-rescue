import json
import struct

from disk_rescue import disks


def ps_of(obj):
    return lambda cmd: obj if isinstance(obj, str) else json.dumps(obj)


def test_list_leaves_out_system_and_boot():
    data = [
        {"Number": 0, "FriendlyName": "Sys", "SerialNumber": "A", "Size": 1, "BusType": "NVMe", "IsSystem": True, "IsBoot": True, "LogicalSectorSize": 512},
        {"Number": 2, "FriendlyName": " Boot ", "SerialNumber": "B", "Size": 1, "BusType": "SATA", "IsSystem": False, "IsBoot": True, "LogicalSectorSize": 512},
        {"Number": 3, "FriendlyName": " USB Disk ", "SerialNumber": " S3 ", "Size": 1000, "BusType": "USB", "IsSystem": False, "IsBoot": False, "LogicalSectorSize": 4096},
        {"Number": 1, "FriendlyName": "Other", "SerialNumber": None, "Size": 5, "BusType": "SATA", "IsSystem": False, "IsBoot": False, "LogicalSectorSize": None},
    ]
    r = disks.list_disks(ps_of(data))
    assert [d["number"] for d in r] == [1, 3]
    assert r[1] == {"number": 3, "name": "USB Disk", "serial": "S3", "size": 1000, "bus": "USB",
                    "sector": 4096, "path": r"\\.\PhysicalDrive3"}
    assert r[0]["sector"] == 512 and r[0]["serial"] == ""


def test_list_single_object_and_empty():
    one = {"Number": 4, "FriendlyName": "X", "SerialNumber": "s", "Size": 9, "BusType": 7, "IsSystem": False, "IsBoot": False, "LogicalSectorSize": 512}
    assert disks.list_disks(ps_of(one))[0]["number"] == 4
    assert disks.list_disks(ps_of("")) == []


def test_numeric_bus():
    def d(n, b):
        return {"Number": n, "FriendlyName": "", "SerialNumber": "", "Size": 1, "BusType": b, "IsSystem": False, "IsBoot": False}
    r = disks.list_disks(ps_of([d(1, 7), d(2, 17), d(3, 11), d(4, 12)]))
    assert [x["bus"] for x in r] == ["USB", "NVMe", "SATA", "SD"]


def test_drive_disk():
    parts = [{"DiskNumber": 0, "DriveLetter": "C"}, {"DiskNumber": 3, "DriveLetter": 68},
             {"DiskNumber": 1, "DriveLetter": None}, {"DiskNumber": 5, "DriveLetter": "E"}]
    ps = ps_of(parts)
    assert disks.drive_disk("E:\\x", ps) == 5
    assert disks.drive_disk("D:\\", ps) == 3
    assert disks.drive_disk("Z:\\", ps) is None
    assert disks.drive_disk(r"\\nas\share\f", ps) is None


def test_space_needed():
    G = 1 << 30
    r = [(0, 100), (G + 5, 200)]
    assert disks.space_needed(r, "NTFS") == 300
    assert disks.space_needed(r, "exFAT") == 2 * G
    assert disks.space_needed([(G - 10, 20)], "exFAT") == 2 * G
    assert disks.space_needed([(G - 10, 20)], "NTFS") == 20


def test_check_place(tmp_path):
    ps = ps_of([{"DiskNumber": 2, "DriveLetter": tmp_path.drive[0] if tmp_path.drive else "C"}])
    kw = dict(fs="NTFS")
    assert disks.check_place(tmp_path / "nope", 9, 1, 1, ps, **kw)["code"] == "not_found"
    r = disks.check_place(tmp_path, 2, 1, 1, ps, free=100, **kw)
    assert r["code"] == "same_disk" and not r["ok"]
    r = disks.check_place(tmp_path, 9, 50, 60, ps, free=10, **kw)
    assert r["code"] == "no_space" and not r["ok"]
    r = disks.check_place(tmp_path, 9, 50, 500, ps, free=100, **kw)
    assert r["code"] == "tight" and r["ok"]
    r = disks.check_place(tmp_path, 9, 50, 60, ps, free=100, **kw)
    assert r["code"] == "ok" and r["ok"] and r["free"] == 100 and r["fs"] == "NTFS"


def make_desc(vendor, product, serial):
    head = bytearray(36)
    body = b""
    offs = []
    for s in (vendor, product, None, serial):
        if s is None:
            offs.append(0)
            continue
        offs.append(36 + len(body))
        body += s.encode() + b"\x00"
    struct.pack_into("<IIII", head, 12, *offs)
    return bytes(head) + body


def test_parse_descriptor():
    b = make_desc("  WDC     ", "WD10EZEX-00BN5A0 ", "  WD-WCC3F1234567  ")
    assert disks.parse_descriptor(b) == ("WDC     WD10EZEX-00BN5A0".replace("     ", " "), "WD-WCC3F1234567")
    b2 = make_desc("  WDC     ", "WD10EZEX-00BN5A0 ", None)
    assert disks.parse_descriptor(b2) == ("WDC WD10EZEX-00BN5A0", "")


def test_identity_plain_file(tmp_path):
    f = tmp_path / "img.bin"
    f.write_bytes(b"x" * 12345)
    i = disks.identity(str(f))
    assert i["size"] == 12345 and i["serial"] == "" and i["model"] == ""


def test_same_disk():
    a = {"size": 1, "serial": "s", "model": "m"}
    assert disks.same_disk(a, dict(a))
    assert not disks.same_disk(a, {**a, "serial": "t"})
    assert not disks.same_disk(a, {**a, "size": 2})
    assert not disks.same_disk(a, {**a, "model": "n"})


def test_gib_text():
    assert disks.gib_text(10**12) == "1000 GB (931 GiB)"
    assert disks.gib_text(5 * 10**9) == "5.0 GB (4.7 GiB)"
