"""Project browser JSON from the existing public site_data.json schema.

These outputs contain only data already in the canonical public export. The
Pages packager must not copy similarly named files from the working tree.
"""

import json
import re
from pathlib import Path

SUMMARY_FIELDS = (
    "schema_version",
    "generated",
    "build",
    "summary",
    "stats",
    "geography_stats",
    "gender_stats",
    "age_stats",
    "generation_stats",
    "institutions_stats",
    "word_cloud",
)


def browser_payloads(site_data: dict) -> dict[str, object]:
    required = {*SUMMARY_FIELDS, "scholars", "timeline", "network"}
    if not isinstance(site_data, dict) or not required <= site_data.keys():
        raise ValueError("The canonical public export lacks required browser data fields")

    scholars = site_data["scholars"]
    stats = site_data["summary"]
    count = stats.get("total_scholars") if isinstance(stats, dict) else None
    if (
        not isinstance(scholars, list)
        or any(not isinstance(scholar, dict) for scholar in scholars)
        or type(count) is not int
        or count <= 0
        or count != len(scholars)
    ):
        raise ValueError("The public catalogue is empty or disagrees with its scholar count")

    timeline = site_data["timeline"]
    if not isinstance(timeline, dict) or any(
        not isinstance(year, str)
        or re.fullmatch(r"[0-9]{4}", year) is None
        or not isinstance(year_data, dict)
        for year, year_data in timeline.items()
    ):
        raise ValueError("The public timeline must contain four-digit year objects")
    network = site_data["network"]
    if not isinstance(network, dict):
        raise ValueError("The public network must be an object")

    summary = {field: site_data[field] for field in SUMMARY_FIELDS}
    summary["scholars"] = [
        {key: value for key, value in scholar.items() if key != "talks"}
        for scholar in scholars
    ]
    return {
        "site_data_summary.json": summary,
        "site_data_scholars.json": scholars,
        "site_data_timeline.json": timeline,
        "site_data_network.json": network,
        **{f"site_data_timeline_{year}.json": chunk for year, chunk in timeline.items()},
    }


def write_browser_payloads(site_data: dict, dest: Path = Path(".")) -> None:
    for name, payload in browser_payloads(site_data).items():
        with (dest / name).open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
