"""%LOCALAPPDATA%\\disk-rescue\\settings.json, read and written whole. Holds the language (R31);
pywebview's storage would be lost with its cache, so the choice lives here."""
import json
import os

LANGUAGES = ("en", "ms")


def data_dir():
    """The app's own folder: settings, the WebView2 data and the demo disk."""
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "disk-rescue")


def load():
    try:
        with open(os.path.join(data_dir(), "settings.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(d):
    os.makedirs(data_dir(), exist_ok=True)
    path = os.path.join(data_dir(), "settings.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(path + ".tmp", path)


def language():
    lang = load().get("language")
    return lang if lang in LANGUAGES else "en"


def set_language(code):
    if code not in LANGUAGES:
        raise ValueError("unknown language")
    d = load()
    d["language"] = code
    save(d)
