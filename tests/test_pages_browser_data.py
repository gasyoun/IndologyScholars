"""Regression checks for the split data requested by the published browser."""

import json
from pathlib import Path

import pytest

import prepare_pages_artifact as pages
from browser_data_payloads import browser_payloads, write_browser_payloads


ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sample_public_data():
    return {
        "schema_version": "1.0.0",
        "generated": "2026-12-16",
        "build": {"source": "synthetic test"},
        "summary": {"total_scholars": 2},
        "stats": [],
        "geography_stats": {},
        "gender_stats": {},
        "age_stats": [],
        "generation_stats": [],
        "institutions_stats": [],
        "word_cloud": [],
        "scholars": [
            {"id": 1, "name": "Fixture A", "talks": [{"year": "2026", "title": "A"}]},
            {"id": 2, "name": "Fixture B", "talks": []},
        ],
        "timeline": {"2026": {"Zograf": [{"id": 1}], "Roerich": []}},
        "network": {"nodes": [{"id": 1}, {"id": 2}], "links": []},
        "historical_scholars": [],
    }


def test_pages_artifact_derives_chunks_and_ignores_worktree_payloads(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = sample_public_data()
    canonical = tmp_path / "site_data.json"
    canonical.write_text(json.dumps(source), encoding="utf-8")
    for name in (
        "site_data_summary.json",
        "site_data_scholars.json",
        "site_data_timeline_2099.json",
        "site_data_unapproved.json",
    ):
        (tmp_path / name).write_text('{"sentinel": "not part of the public export"}', encoding="utf-8")

    dest = tmp_path / "_site"
    pages.populate_site(dest)

    assert (dest / "site_data.json").read_bytes() == canonical.read_bytes()
    expected_paths = {
        "site_data_summary.json",
        "site_data_scholars.json",
        "site_data_timeline.json",
        "site_data_timeline_2026.json",
        "site_data_network.json",
    }
    assert {path.name for path in dest.glob("site_data_*.json")} == expected_paths
    summary = read_json(dest / "site_data_summary.json")
    scholars = read_json(dest / "site_data_scholars.json")
    assert summary["summary"]["total_scholars"] == len(summary["scholars"]) == len(scholars) == 2
    assert summary["scholars"] == [{"id": 1, "name": "Fixture A"}, {"id": 2, "name": "Fixture B"}]
    assert "historical_scholars" not in summary
    assert scholars == source["scholars"]
    assert read_json(dest / "site_data_timeline.json") == source["timeline"]
    assert read_json(dest / "site_data_timeline_2026.json") == source["timeline"]["2026"]
    assert read_json(dest / "site_data_network.json") == source["network"]


@pytest.mark.parametrize("problem", ["count", "invalid_year", "missing_network"])
def test_invalid_canonical_data_cannot_produce_chunks(tmp_path, problem):
    data = sample_public_data()
    if problem == "count":
        data["summary"]["total_scholars"] = 0
    elif problem == "invalid_year":
        data["timeline"] = {"not-a-year": {}}
    else:
        del data["network"]

    with pytest.raises(ValueError):
        write_browser_payloads(data, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_current_public_export_matches_every_generated_chunk():
    canonical = read_json(ROOT / "site_data.json")
    payloads = browser_payloads(canonical)
    for name, payload in payloads.items():
        assert read_json(ROOT / name) == payload, name
