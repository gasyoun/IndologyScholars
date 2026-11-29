#!/usr/bin/env python3
"""publication_tree_hashes.py — sha256 of every file a generator run leaves behind.

H7242 proof instrument (slice 3+). Two sources, unioned:

* the generator's own output enumeration, `generated_manifest_paths()` (root
  pages + the generated directories) — 4,345 paths on the 2026-11-29 tree;
* every path `git ls-files -c -o --exclude-standard` lists in the checkout
  (tracked + untracked-not-ignored).

The second source is load-bearing: the generator's enumeration is NOT the set
of files it writes — `nlp/index.html` and `collaboration/index.html` are
written by a run and enumerated by neither the root list nor the directory
list (found 29-11-2026 by a negative control: a marker in `nlp_body.html`
changed `nlp/index.html` and no manifest-enumerated file). Hashing the bytes
of the union covers every written file whether or not it is enumerated, and
independently of the generator's own manifest, which reuses pre-recorded
hashes for some entries.

    restore the tree; PYTHONHASHSEED=0 python generate_publication_pages.py
    python tools/publication_tree_hashes.py golden.txt      # on the reference generator
    ... apply the change, same two commands, changed.txt ...
    cmp golden.txt changed.txt                              # 0 lines differ = byte-identical

Run from the repository root (the generator is imported from the cwd).
"""
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

import generate_publication_pages as generator  # noqa: E402


def checkout_files():
    """Every path git lists: tracked + untracked-not-ignored (an empty set without git)."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"],
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {Path(part.decode("utf-8")) for part in listed.split(b"\0") if part}


def tree_paths():
    paths = set(checkout_files())
    paths.update(generator.generated_manifest_paths())
    return sorted(paths, key=lambda p: p.as_posix())


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    rows = []
    missing = []
    for path in tree_paths():
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            rows.append(f"{digest}  {path.as_posix()}")
        elif path in set(generator.generated_manifest_paths()):
            missing.append(path.as_posix())
    Path(argv[1]).write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"hashed={len(rows)} missing={len(missing)} -> {argv[1]}")
    if missing:
        print("MISSING: " + ", ".join(missing[:20]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
