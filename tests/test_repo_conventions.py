"""Mechanically verifiable repository conventions (extracted from CLAUDE.md)."""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_geography_json_valid():
    path = ROOT / "assets" / "data" / "geography.json"
    assert path.exists(), "assets/data/geography.json must exist"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, (dict, list)) and len(data) > 0


def test_normalize_affiliation_canonical():
    helpers = ROOT / "publication_helpers.py"
    assert "def normalize_affiliation(" in helpers.read_text(encoding="utf-8")
    allowed = {"publication_helpers.py", "generate_publication_pages.py", "test_repo_conventions.py"}
    duplicates = [
        str(p.relative_to(ROOT)).replace("\\", "/")
        for p in ROOT.rglob("*.py")
        if "def normalize_affiliation(" in p.read_text(encoding="utf-8", errors="ignore")
        and p.name not in allowed
    ]
    assert not duplicates, f"Duplicate normalize_affiliation definitions: {duplicates}"


def test_biography_source_of_truth_exists():
    bio = ROOT / "pipeline" / "biography.py"
    assert bio.exists(), "pipeline/biography.py must exist"
    assert "BIOGRAPHICAL_DATA" in bio.read_text(encoding="utf-8")
