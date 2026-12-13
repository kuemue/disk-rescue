"""Privacy gate: fail if any banned word appears in a tracked file or in this branch's commits.

The banned list lives outside the repo (it would leak what it protects). Point DR_BANNED_LIST at it.
Without the list this script fails, so a push cannot skip the check by mistake.
"""
import os
import subprocess
import sys


def banned_words(path):
    words = []
    for line in open(path, encoding="utf-8"):
        w = line.strip().strip('"')
        if w and not line.startswith("#"):
            words.append(w.lower())
    return words


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=False).stdout.decode("utf-8", "replace")


def main():
    path = os.environ.get("DR_BANNED_LIST", "")
    if not path or not os.path.isfile(path):
        print("privacy check: set DR_BANNED_LIST to the banned list file. Stopping.")
        return 1
    words = banned_words(path)
    base = os.environ.get("DR_BASE", "origin/main")
    hits = []
    for f in git("ls-files", "-z").split("\0"):
        if not f or not os.path.isfile(f):
            continue
        low = f.lower()
        if any(w in low for w in words):
            hits.append(f"file name: {f}")
        try:
            text = open(f, "rb").read().decode("utf-8", "replace").lower()
        except OSError:
            continue
        hits += [f"{f}: banned word #{i + 1}" for i, w in enumerate(words) if w in text]
    history = git("log", "-p", "--format=%an %ae%n%B", f"{base}..HEAD").lower()
    hits += [f"commit history: banned word #{i + 1}" for i, w in enumerate(words) if w in history]
    if hits:
        print("privacy check FAILED (word numbers refer to the banned list):")
        print("\n".join(hits))
        return 1
    print(f"privacy check: OK ({len(words)} words, tracked files and commits since {base})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
