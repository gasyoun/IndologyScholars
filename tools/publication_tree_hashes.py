#!/usr/bin/env python3
"""publication_tree_hashes.py — sha256 of the whole generated publication tree.

H7242 proof instrument (slice 3+). The generator enumerates its own output in
`generated_manifest_paths()` (root pages + the generated directories); this
script hashes the BYTES of every one of those paths — independently of the
generator's own manifest, which reuses pre-recorded hashes for some entries —
and writes one `sha256  path` line per file, sorted by path.

    restore the tree; PYTHONHASHSEED=0 python generate_publication_pages.py
    python tools/publication_tree_hashes.py golden.txt      # on the reference generator
    ... apply the change, same two commands, changed.txt ...
    cmp golden.txt changed.txt                              # 0 lines differ = byte-identical

Run from the repository root (the generator is imported from the cwd).
"""
import hashlib
import sys
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

import generate_publication_pages as generator  # noqa: E402


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    rows = []
    missing = []
    for path in generator.generated_manifest_paths():
        if path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            rows.append(f"{digest}  {path.as_posix()}")
        else:
            missing.append(path.as_posix())
    Path(argv[1]).write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"hashed={len(rows)} missing={len(missing)} -> {argv[1]}")
    if missing:
        print("MISSING: " + ", ".join(missing[:20]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
