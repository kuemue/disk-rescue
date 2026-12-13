"""disk-rescue.exe: the window (asks for admin), --demo (no admin), --selftest (CI), and the expert
command line `copy <disk> <folder>` (R32 to R34). The .exe has no UAC manifest: the window relaunches
itself with "runas", so the demo and the self-test never ask for admin."""
import ctypes
import os
import subprocess
import sys
import threading

USAGE = "Usage: disk-rescue.exe [--demo [--tour] | --selftest | copy <disk number> <folder>]"
WEBVIEW2_KEY = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_LINK = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
SELFTEST_JS = ("setTimeout(function () { window.pywebview.api.selftest("
               "document.getElementById('loading').hidden); }, 3000);")


def launch_plan(argv, is_admin):
    """What to do: window | relaunch_admin | demo | tour | selftest | copy | copy_refused | usage."""
    if argv == ["--demo", "--tour"]:
        return "tour"
    if argv == ["--demo"]:
        return "demo"
    if argv[:1] == ["--selftest"]:
        return "selftest"
    if argv[:1] == ["copy"]:
        if len(argv) != 3:
            return "usage"
        return "copy" if is_admin else "copy_refused"
    if argv:
        return "usage"
    return "window" if is_admin else "relaunch_admin"


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    plan = launch_plan(argv, is_admin())
    if plan in ("copy", "copy_refused", "usage"):
        _attach_console()
    if plan == "usage":
        print(USAGE)
        return 2
    if plan == "copy_refused":
        print("Run this from an administrator terminal.")
        return 1
    if plan == "copy":
        return run_copy(argv[1], argv[2])
    if plan == "relaunch_admin":
        return _relaunch_admin(argv)
    if plan == "tour":
        return run_tour()
    return run_window(demo=plan in ("demo", "selftest"), selftest=plan == "selftest")


def _relaunch_admin(argv):
    """The UAC prompt: start the same program again as admin, then this copy exits."""
    if getattr(sys, "frozen", False):
        args = argv
    else:
        args = ["-m", "disk_rescue"] + argv
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, subprocess.list2cmdline(args), None, 1)
    return 0 if r > 32 else 1         # 32 or less: the person said No, or it failed


def _attach_console():
    """The .exe is built without a console; print into the terminal that started it."""
    if not getattr(sys, "frozen", False):
        return
    ATTACH_PARENT_PROCESS = -1
    if ctypes.windll.kernel32.AttachConsole(ATTACH_PARENT_PROCESS):
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stderr = sys.stdout


def webview2_installed():
    import winreg
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, WEBVIEW2_KEY),
                      (winreg.HKEY_LOCAL_MACHINE, WEBVIEW2_KEY.replace("SOFTWARE\\", "SOFTWARE\\WOW6432Node\\")),
                      (winreg.HKEY_CURRENT_USER, WEBVIEW2_KEY)):
        try:
            with winreg.OpenKey(hive, key) as k:
                pv = winreg.QueryValueEx(k, "pv")[0]
            if pv and pv != "0.0.0.0":
                return True
        except OSError:
            pass
    return False


def run_window(demo=False, selftest=False, tour_place=None):
    if not webview2_installed():
        if selftest:                  # no message box: nobody is there to close it
            return 3
        ctypes.windll.user32.MessageBoxW(
            None, "Disk Rescue needs Microsoft Edge WebView2. Download it free from Microsoft:\n\n"
                  + WEBVIEW2_LINK, "Disk Rescue", 0x30)
        return 1
    import webview

    from . import settings
    from .api import Api

    api = Api(demo=demo, tour_place=tour_place)
    ui = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "index.html")
    if tour_place:
        from . import tour
        size = dict(width=tour.WIDTH, height=tour.HEIGHT, x=0, y=0, on_top=True)
        title = tour.TITLE
    else:
        size = dict(width=1100, height=720)
        title = "Disk Rescue" + (" (demo)" if demo and not selftest else "")
    window = webview.create_window(title, ui, js_api=api, min_size=(900, 600), **size)
    api._window = window
    window.events.closing += api.on_closing

    guard = threading.Timer(90 if tour_place else 45, window.destroy)   # --selftest: never hang the CI job
    guard.daemon = True                             # and never keep the program alive after the window closed

    def after_start():
        if tour_place:
            from . import tour
            guard.start()
            tour.run(window, api)
        if selftest:
            guard.start()
            if window.events.loaded.wait(30):
                window.evaluate_js(SELFTEST_JS)

    os.makedirs(settings.data_dir(), exist_ok=True)
    try:
        webview.start(after_start, private_mode=False, storage_path=settings.data_dir())
    finally:
        guard.cancel()
        api._job.close()
    if selftest:
        return 0 if api._selftest else 1
    return 0


def run_tour():
    """--demo --tour: the window walks itself through the five steps, for the Threads video (task 13)."""
    from . import tour
    place = tour.Place()
    try:
        return run_window(demo=True, tour_place=place.path)
    finally:
        place.close()


def run_copy(disk, folder):
    """R34: the copier alone, the whole disk, into <folder>\\Disk Rescue - <model> <serial>\\."""
    from . import disks
    from .copier import Copier, RescueError
    from .job import open_disk, rescue_folder
    from .store import Store

    try:
        number = int(disk)
    except ValueError:
        print("The disk is its number from Disk Management, for example: copy 2 D:\\Rescue")
        return 2
    listed = {d["number"]: d for d in disks.list_disks()}
    if number not in listed:
        print(f"Disk {number} is not in the list. The system disk is never offered.")
        return 1
    if not os.path.isdir(folder):
        print(f"The folder {folder} does not exist.")
        return 1
    if disks.check_place(folder, number, 0, 0)["code"] == "same_disk":
        print("That folder is on the broken disk. Pick a folder on another disk.")
        return 1
    stop = threading.Event()
    store = cop = None
    try:
        src, ident = open_disk(listed[number]["path"])
        out = rescue_folder(folder, ident)
        os.makedirs(out, exist_ok=True)
        store = Store(os.path.join(out, "copy"), src.size)
        cop = Copier(src, store, os.path.join(out, "rescue.map"), log=print, stop=stop)
        print(f"Copying disk {number} ({disks.gib_text(src.size)}) into {out}. Ctrl+C pauses.")
        result = [1]
        worker = threading.Thread(target=_copy, args=(cop, result), daemon=True)
        worker.start()
        while worker.is_alive():
            try:
                worker.join(0.5)
            except KeyboardInterrupt:
                print("Pausing at the next safe point...")
                stop.set()
        return result[0]
    except (RescueError, OSError) as e:
        print(getattr(e, "text", None) or str(e))
        return 1
    finally:
        if cop:
            cop.close()
        if store:
            store.close()


def _copy(cop, result):
    from .copier import RescueError, Stopped
    try:
        cop.run()
        print("Done.")
        result[0] = 0
    except Stopped:
        print("Paused. Run the same command again to continue.")
        result[0] = 0
    except RescueError as e:
        print(e.text)


if __name__ == "__main__":
    sys.exit(main())
