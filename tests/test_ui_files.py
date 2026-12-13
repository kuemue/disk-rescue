"""Static checks on the window's web page (no browser)."""
import os
import re

UI = os.path.join(os.path.dirname(os.path.dirname(__file__)), "disk_rescue", "ui")


def read(name):
    with open(os.path.join(UI, name), encoding="utf-8") as f:
        return f.read()


def lang_keys(src, code):
    block = re.search(r"\n  %s: \{\n(.*?)\n  \}," % code, src, re.S).group(1)
    return set(re.findall(r"^    (\w+): ", block, re.M))


def test_every_key_used_exists_in_en_and_ms():
    src = read("i18n.js")
    en, ms = lang_keys(src, "en"), lang_keys(src, "ms")
    assert en and en == ms, sorted(en ^ ms)
    html, js = read("index.html"), read("app.js")
    used = set(re.findall(r'data-i18n="(\w+)"', html))
    used |= set(re.findall(r"\bt\('(\w+)'", js))
    used |= set(re.findall(r"'(st_\w+)'", js))  # result states in STATE_PILL
    assert used, "no keys found: the regexes no longer match app.js"
    assert used <= en, sorted(used - en)


def test_no_innerhtml():
    # names come from a damaged disk: api values go in as textContent only
    for name in ("index.html", "app.js", "mock.js", "i18n.js"):
        assert "innerHTML" not in read(name), name
        assert "outerHTML" not in read(name), name
        assert "insertAdjacentHTML" not in read(name), name


def test_no_network_urls():
    for name in os.listdir(UI):
        urls = re.findall(r"https?://[^\s\"')]+", read(name))
        assert all(u.startswith("https://go.microsoft.com/") for u in urls), (name, urls)
