import datetime as dt
import csv
import hashlib
import html
import json
import re
import sqlite3
import struct
import subprocess
import sys
import zlib

LEGACY_REDIRECT_PATHS = set()
MANIFEST_HASHES = {}
MANIFEST_SIZES = {}
import jinja2
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from classification_overrides import CLASSIFICATION_OVERRIDES, MESO_LABELS
from keyword_filtering import (
    KEYWORD_STOPLIST,
    clean_public_keywords,
    keyword_filter_decision,
    public_keyword_label,
)
from publication_helpers import (
    AUTHOR_NAME,
    assign_public_ids,
    build_presentation_slug_map,
    GENERATION_COHORTS,
    OG_IMAGE_PATH,
    PUBLIC_ID_CSS,
    SITE_NAME,
    SITE_NAME_RU,
    SITE_URL,
    THEME_LABELS,
    clean_text,
    cluster_robust_proportion_interval,
    describe_year_span,
    wilson_interval,
    esc,
    json_ld,
    load_authority_overrides,
    load_site_data,
    normalize_time_interval,
    organization_structured_data,
    page_shell,
    place_structured_data,
    site_url,
    slugify,
    theme_label,
    clean_person_urls,
)


DB_PATH = "conferences.db"
# Teacher's Yandex Form that receives pasted vote JSON (see docs/voting-admin-collection-options.md).
# This is the PUBLIC respondent link (/u/<id>/), not the /admin/.../edit editor URL.
# Set to empty to fall back to copy-only.
VOTE_TEACHER_FORM_URL = "https://forms.yandex.ru/u/6a28f0e995add5b922d0f14c"
BUILD_DATE = dt.date.today().isoformat()


def _recorded_citation_version():
    """The version already published in CITATION.cff, or None if unreadable.

    Read as a FLOOR, never as the answer: see `_latest_release_version`.
    """
    try:
        with open("CITATION.cff", encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r'\s*version:\s*"?(\d+\.\d+\.\d+)"?\s*$', line)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return None


def _latest_release_version():
    """Latest RELEASE tag (CITATION.cff version), so a manual version bump
    survives the next auto-rebuild instead of being clobbered by a hardcoded
    string (H790 finding: v1.1.0 was bumped in CITATION.cff then silently
    reverted to 1.0.0 by the next rebuild commit).

    Only `v<semver>` tags count. A bare `git describe --tags` takes ANY tag,
    including the `reserve-vX.Y.Z` refs that `Uprava/tools/cut_release.py`
    pushes to claim a version number before a release exists — on 06-08-2026
    exactly that leaked into a published `CITATION.cff` as
    `version: "reserve-v1.6.0"`, and came back as a rebase conflict during the
    very release the reservation was protecting (H1899).

    The tag list alone is still not enough, because it is read in a RACE with
    the release itself: the rebuild is triggered by the release commit, and the
    tag is pushed after that commit lands. On 14-08-2026 the run for
    `chore(release): 1.12.1 (#233)` started 3 s after the merge, saw only up to
    `v1.7.0`, and rewrote the freshly published `version: "1.12.1"` back to
    `"1.7.0"` — the exact H790 regression, re-entering through a door H790's
    tag lookup had left open. `fetch-depth: 0` does not help; the tag did not
    exist yet. So the version already recorded in CITATION.cff is taken as a
    FLOOR: this function may raise the published version, never lower it.
    """
    recorded = _recorded_citation_version()
    tagged = None
    try:
        tags = subprocess.run(
            ["git", "tag", "--list", "v[0-9]*", "--sort=-v:refname"],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        for tag in tags:
            if re.fullmatch(r"v\d+\.\d+\.\d+", tag):
                tagged = tag[1:]
                break
    except Exception:
        tagged = None

    def _key(v):
        return tuple(int(p) for p in v.split("."))

    candidates = [v for v in (tagged, recorded) if v]
    if not candidates:
        return "1.0.0"
    return max(candidates, key=_key)


RELEASE_VERSION = _latest_release_version()
DATA_SCHEMA_VERSION = "1.0.0"
PIPELINE_VERSION = "2026-05-25"
PUBLIC_DIRS = ["assets", "conferences", "p", "themes", "topics", "generations", "meso", "gumilyov", "videos", "findings", "cities", "institutions", "keywords"]
# autoescape: pre-built HTML is passed explicitly via |safe; this escapes every
# other (scalar) value by default so a scraped name can't inject markup.
_JINJA_ENV = jinja2.Environment(loader=jinja2.FileSystemLoader("templates"), autoescape=True)
PRESENTATION_SLUG_BY_ID = {}
MIN_PUBLIC_MESO_PRESENTATIONS = 2
PRESENTATIONS_PER_PAGE = 120
SEO_TITLE_BRAND = "Индологический архив"


def ensure_dirs():
    for dirname in PUBLIC_DIRS:
        Path(dirname).mkdir(exist_ok=True)


def write_text(path, content):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    byte_content = content.encode("utf-8")
    rel_path = str(path).replace("\\", "/")
    MANIFEST_HASHES[rel_path] = hashlib.sha256(byte_content).hexdigest()
    MANIFEST_SIZES[rel_path] = len(byte_content)
    Path(path).write_text(content, encoding="utf-8", newline="\n")

def write_bytes(path, byte_content):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    rel_path = str(path).replace("\\", "/")
    MANIFEST_HASHES[rel_path] = hashlib.sha256(byte_content).hexdigest()
    MANIFEST_SIZES[rel_path] = len(byte_content)
    Path(path).write_bytes(byte_content)


def file_size_label(path):
    target = Path(path)
    if not target.exists():
        return "not generated"
    size = target.stat().st_size
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
        size /= 1024


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def generated_manifest_paths():
    roots = [
        "404.html",
        "CITATION.cff",
        "data_dictionary.md",
        "datapackage.json",
        "download-data.html",
        "data-quality.html",
        "en.html",
        "how-to-cite.html",
        "index.html",
        "indologiya-v-rossii.html",
        "sanskritologiya-v-rossii.html",
        "known-limitations.html",
        "methodology.html",
        "hypotheses.html",
        "classification-criteria.html",
        "metrics-guide.html",
        "networks.html",
        "sociology.html",
        "sociology-en.html",
        "gatekeeping.html",
        "gatekeeping-en.html",
        "known-relationships.html",
        "indologists.html",
        "docs.html",
        "offline.html",
        "robots.txt",
        "search.html",
        "search-index.json",
        "service-worker.js",
        "site.webmanifest",
        "site_data.json",
        "sitemap.xml",
        "voting.html",
    ]
    directories = ["analytics_output", "assets", "cities", "conferences", "p", "findings", "generations", "gumilyov", "institutions", "keywords", "meso", "s", "themes", "topics", "videos", "curation", "docs"]
    paths = [Path(path) for path in roots]
    for dirname in directories:
        root = Path(dirname)
        if root.exists():
            paths.extend(path for path in root.rglob("*") if path.is_file())
    excluded = {
        Path("analytics_output/publication_file_manifest.csv"),
        Path("analytics_output/publication_file_manifest.json"),
    }
    return sorted({path for path in paths if path.exists() and path not in excluded}, key=lambda p: str(p).replace("\\", "/"))


def generate_publication_file_manifest():
    rows = []
    for path in generated_manifest_paths():
        rel = str(path).replace("\\", "/")
        if rel in MANIFEST_HASHES:
            sha = MANIFEST_HASHES[rel]
            size = MANIFEST_SIZES[rel]
        else:
            sha = file_sha256(path)
            size = path.stat().st_size
        rows.append({
            "path": rel,
            "size_bytes": size,
            "sha256": sha,
        })

    Path("analytics_output").mkdir(exist_ok=True)
    csv_path = Path("analytics_output/publication_file_manifest.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["path", "size_bytes", "sha256"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    payload = {
        "schema_version": DATA_SCHEMA_VERSION,
        "generated": BUILD_DATE,
        "build": {
            "source": "IndologyScholars",
            "pipeline_version": PIPELINE_VERSION,
            "generator": "generate_publication_pages.py",
        },
        "file_count": len(rows),
        "files": rows,
    }
    write_text("analytics_output/publication_file_manifest.json", json.dumps(payload, ensure_ascii=False, indent=2))
    return len(rows)


def normalize_affiliation(aff):
    value = (aff or "").lower()
    if "ивр " in value or "восточных рукописей" in value:
        return "ИВР РАН"
    if "ив ран" in value or "востоковедения ран" in value or "ивран" in value:
        return "ИВ РАН"
    if "спбгу" in value or "петербургский" in value:
        return "СПбГУ"
    if "мгу" in value or "ломоносова" in value:
        return "МГУ"
    if "вшэ" in value or "высшая школа" in value:
        return "НИУ ВШЭ"
    if "рггу" in value or "гуманитарный" in value:
        return "РГГУ"
    if "маэ" in value or "кунсткамера" in value:
        return "МАЭ РАН"
    if "эрмитаж" in value:
        return "Государственный Эрмитаж"
    if "институт философии" in value or "иф ран" in value:
        return "ИФ РАН"
    if "независим" in value or "independent" in value:
        return "Независимые исследователи"
    return None


def series_slug(series):
    return "zograf" if "Zograf" in (series or "") else "roerich"


def series_label(series, lang="en"):
    is_zograf = series_slug(series) == "zograf"
    if lang == "ru":
        return "Зографские чтения" if is_zograf else "Рериховские чтения"
    return "Zograf Readings" if is_zograf else "Roerich Readings"


def conference_path(series, year):
    return f"conferences/{series_slug(series)}-{year}.html"


def initialize_presentation_slugs(records):
    global PRESENTATION_SLUG_BY_ID
    PRESENTATION_SLUG_BY_ID = build_presentation_slug_map(records)


def presentation_path(presentation_id, title=None):
    pid = clean_text(presentation_id)
    slug = PRESENTATION_SLUG_BY_ID.get(pid)
    if not slug and title:
        slug = slugify(title, pid.lower().replace("_", "-") or "presentation")
    return f"p/{slug or pid}.html"


def theme_path(code):
    return f"themes/{slugify(code, 'theme')}.html"


def topic_path(code):
    return f"topics/{slugify(code, 'topic')}.html"


def generations_path():
    return "generations/"


def collaboration_path():
    return "collaboration/"


def nlp_path():
    return "nlp/"


def meso_path(code):
    return f"meso/{slugify(code, 'meso')}.html"


def gumilyov_path(level):
    return f"gumilyov/level-{int(level)}.html"


def videos_year_path(year):
    return f"videos/year-{int(year)}.html"


GUMILYOV_LEVELS = {
    0: {
        "ru": "Ожидает разметки",
        "en": "Awaiting classification",
        "short_ru": "Не размечен",
        "short_en": "Unclassified",
        "description": "Доклады, добавленные в корпус после последнего завершенного классификационного прохода.",
    },
    1: {
        "ru": "Микроуровень",
        "en": "Micro level",
        "short_ru": "Микро",
        "short_en": "Micro",
        "description": "Доклады, сосредоточенные на конкретном тексте, авторе, памятнике, термине или локальном кейсе.",
    },
    2: {
        "ru": "Региональный уровень",
        "en": "Regional level",
        "short_ru": "Региональный",
        "short_en": "Regional",
        "description": "Доклады, связывающие материал с историко-культурной областью, традицией, школой, регионом или эпохой.",
    },
    3: {
        "ru": "Глобальный уровень",
        "en": "Global level",
        "short_ru": "Глобальный",
        "short_en": "Global",
        "description": "Доклады, формулирующие широкие сравнительные, цивилизационные, методологические или межрегиональные обобщения.",
    },
}

NAMED_TOPICS = {
    "ramayana": {
        "title": "Рамаяна",
        "pattern": r"\bрамаян[а-яё]*\b",
        "description": "Доклады, в названиях которых упомянуты «Рамаяна» или связанные с ней версии и интерпретации.",
        "aliases": ("рамаяна", "рамаяны", "рамаяне", "рамаян"),
    },
    "mahabharata": {
        "title": "Махабхарата",
        "pattern": r"\bмахабхарат[а-яё]*\b",
        "description": "Доклады, в названиях которых упомянуты «Махабхарата» или связанные с ней сюжеты.",
        "aliases": ("махабхарата", "махабхараты", "махабхарате", "махабхарат"),
    },
}


def gumilyov_meta(level):
    try:
        level_int = int(level)
    except (TypeError, ValueError):
        level_int = 0
    return level_int, GUMILYOV_LEVELS.get(level_int, GUMILYOV_LEVELS[0])


L1_DISTRIBUTION_LINKS = {
    "история": ("theme", "history_and_culture"),
    "этнография": ("theme", "history_and_culture"),
    "религия": ("theme", "religion_and_philosophy"),
    "философия": ("theme", "religion_and_philosophy"),
    "литература": ("theme", "literature_and_poetry"),
    "лингвистика": ("theme", "linguistics_and_philology"),
    "искусство и археология": ("theme", "art_and_material_culture"),
    "тибетология": ("meso", "tibetology_himalaya"),
    "прочее": ("theme", "unspecified"),
}


def search_path(query, depth=""):
    return f"{depth}search.html?q={quote(clean_text(query), safe='')}"


def linked_l1_target(label):
    return L1_DISTRIBUTION_LINKS.get(clean_text(label).lower())


def linked_target_href(target, depth=""):
    if not target:
        return None
    kind, code = target
    if kind == "theme":
        return f"{depth}{theme_path(code)}"
    if kind == "meso":
        return f"{depth}{meso_path(code)}"
    return None


def distribution_entries(distribution):
    entries = []
    for raw_part in str(distribution or "").split(";"):
        part = clean_text(raw_part)
        if not part:
            continue
        if part.lower().startswith("l1:"):
            label = clean_text(part.split(":", 1)[1])
            if label:
                entries.append((label, ""))
            continue
        if ":" in part:
            label, count = part.rsplit(":", 1)
            entries.append((clean_text(label), clean_text(count)))
        else:
            entries.append((part, ""))
    return entries


def format_distribution_links(distribution, depth=""):
    links = []
    for label, count in distribution_entries(distribution):
        target = linked_l1_target(label)
        href = linked_target_href(target, depth)
        text = f"{label}: {count}" if count else label
        if href:
            links.append(f'<a class="chip" href="{esc(href)}">{esc(text)}</a>')
        else:
            links.append(f'<span class="chip">{esc(text)}</span>')
    return "".join(links)


def format_keyword_links(terms, depth=""):
    links = []
    for term in clean_public_keywords(str(terms or "").split(",")):
        label = public_keyword_label(term)
        links.append(f'<a class="chip" href="{esc(search_path(term, depth))}">{esc(label)}</a>')
    return "".join(links)


def talk_deep_link(talk, depth=""):
    pid = clean_text(talk.get("presentation_id") or "")
    if pid:
        return f"{depth}{presentation_path(pid)}"
    return f"{depth}{conference_path(talk.get('series_key'), talk.get('year'))}"


def chip_section(title, links):
    if not links:
        return ""
    return f"""
        <section class="link-block">
            <strong>{esc(title)}</strong>
            <div class="chip-list">{''.join(links)}</div>
        </section>
    """


def facet_theme_links(talks, depth="", limit=10):
    counts = defaultdict(int)
    for talk in talks:
        code = (talk.get("theme") or {}).get("code") or "unspecified"
        counts[code] += 1
    return [
        f'<a class="chip" href="{depth}{theme_path(code)}">{esc(theme_label(code, "ru"))} · {talks_count_label(count)}</a>'
        for code, count in sorted(counts.items(), key=lambda item: (-item[1], theme_label(item[0], "ru")))[:limit]
    ]


def facet_conference_links(talks, depth="", limit=10):
    counts = defaultdict(int)
    for talk in talks:
        key = (talk.get("series_key"), talk.get("year"))
        counts[key] += 1
    return [
        f'<a class="chip" href="{depth}{conference_path(series, year)}">{esc(series_label(series, "ru"))} {esc(year)} · {talks_count_label(count)}</a>'
        for (series, year), count in sorted(counts.items(), key=lambda item: (-(int(item[0][1]) if item[0][1] else 0), item[0][0]))[:limit]
    ]


def facet_city_links(talks, depth="", limit=10):
    counts = defaultdict(int)
    for talk in talks:
        city = (talk.get("geography") or {}).get("ru")
        if city and city not in ("Не указана", "Not specified"):
            counts[city] += 1
    return [
        f'<a class="chip" href="{depth}{city_path(city)}">{esc(city)} · {talks_count_label(count)}</a>'
        for city, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def facet_institution_links(talks, depth="", limit=10):
    counts = defaultdict(int)
    for talk in talks:
        institution = normalize_affiliation(talk.get("affiliation"))
        if institution:
            counts[institution] += 1
    return [
        f'<a class="chip" href="{depth}{institution_path(institution)}">{esc(institution)} · {talks_count_label(count)}</a>'
        for institution, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def facet_scholar_links(talks, depth="", limit=12):
    seen_names = {}
    counts = defaultdict(int)
    for talk in talks:
        slug = talk.get("speaker_slug")
        name = talk.get("speaker") or talk.get("speaker_original")
        if not slug or not name:
            continue
        counts[slug] += 1
        seen_names.setdefault(slug, name)
    return [
        f'<a class="chip" href="{profile_href(slug, depth)}">{esc(seen_names[slug])} · {talks_count_label(count)}</a>'
        for slug, count in sorted(counts.items(), key=lambda item: (-item[1], seen_names.get(item[0], "")))[:limit]
    ]


def facet_meso_links(talks, memberships, meso_items_by_code, depth="", limit=12):
    talk_ids = {clean_text(talk.get("presentation_id") or "") for talk in talks}
    talk_ids.discard("")
    links = []
    for code, pids in memberships.items():
        count = len(talk_ids.intersection(pids))
        item = meso_items_by_code.get(code)
        if count and item:
            links.append((item["label"], code, count))
    return [
        f'<a class="chip" href="{depth}{meso_path(code)}">{esc(label)} · {talks_count_label(count)}</a>'
        for label, code, count in sorted(links, key=lambda item: (-item[2], item[0]))[:limit]
    ]


def facet_gumilyov_links(talks, depth="", limit=3):
    counts = defaultdict(int)
    seen = set()
    for talk in talks:
        pid = clean_text(talk.get("presentation_id") or "")
        if pid:
            if pid in seen:
                continue
            seen.add(pid)
        level, meta = gumilyov_meta(talk.get("gumilyov_scale"))
        counts[level] += 1
    return [
        f'<a class="chip" href="{depth}{gumilyov_path(level)}">L{level} {esc(GUMILYOV_LEVELS[level]["short_ru"])} · {talks_count_label(count)}</a>'
        for level, count in sorted(counts.items())[:limit]
    ]


def ru_plural(number, one, few, many):
    value = abs(int(number))
    if 11 <= value % 100 <= 14:
        return many
    if value % 10 == 1:
        return one
    if 2 <= value % 10 <= 4:
        return few
    return many


def talks_count_label(count):
    return f"{count} {ru_plural(count, 'доклад', 'доклада', 'докладов')}"


def presentation_records_label(count):
    return talks_count_label(count)


def is_suspicious_short_title(title):
    value = clean_text(title)
    words = re.findall(r"\w+", value, flags=re.UNICODE)
    if not value:
        return True
    if value.endswith((" в", " и", " к", " о", " по", " для", ":", ",")):
        return True
    return len(words) <= 3


def city_path(city):
    return f"cities/{slugify(city, 'city')}.html"


def institution_path(name):
    return f"institutions/{slugify(name, 'institution')}.html"


def profile_href(slug, depth=""):
    return f"{depth}s/{slug}.html"


def dashboard_search_href(query, depth=""):
    return f"{depth}index.html?search={quote(clean_text(query))}"


def timeline_records(data):
    records = []
    for year, series_groups in data.get("timeline", {}).items():
        for key, talks in series_groups.items():
            for talk in talks:
                record = dict(talk)
                record["year"] = int(year)
                record["series_key"] = key
                record["series_label"] = series_label(key)
                records.append(record)
    return records


def load_csv_rows(path):
    target = Path(path)
    if not target.exists():
        return []
    with target.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_meso_index():
    items = []
    for row in load_csv_rows("article/hypothesis_output/title_keyword_microseries.csv"):
        code = row.get("microseries") or ""
        if not code:
            continue
        items.append(
            {
                "code": code,
                "label": row.get("label") or code,
                "kind": "Мини-серия",
                "count": int(row.get("count") or 0),
                "zograf_count": int(row.get("zograf_count") or 0),
                "roerich_count": int(row.get("roerich_count") or 0),
                "top_terms": row.get("top_terms") or "",
                "distribution": row.get("l1_distribution") or "",
                "examples": row.get("examples") or "",
            }
        )
    for row in load_csv_rows("article/hypothesis_output/title_keyword_linguistics_subfields.csv"):
        approach = row.get("approach") or ""
        if not approach:
            continue
        code = f"linguistics_{approach}"
        label = row.get("label") or approach
        items.append(
            {
                "code": code,
                "label": label[:1].upper() + label[1:],
                "kind": "Подраздел зонтичной рубрики «Лингвистика и филология»",
                "count": int(row.get("count") or 0),
                "zograf_count": int(row.get("zograf_count") or 0),
                "roerich_count": int(row.get("roerich_count") or 0),
                "top_terms": row.get("top_terms") or "",
                "distribution": "L1: лингвистика",
                "examples": row.get("examples") or "",
            }
        )
    known = {item["code"] for item in items}
    for code, label in MESO_LABELS.items():
        if code not in known:
            items.append(
                {
                    "code": code,
                    "label": label,
                    "kind": "Экспертный мезоуровень",
                    "count": 0,
                    "zograf_count": 0,
                    "roerich_count": 0,
                    "top_terms": "",
                    "distribution": "",
                    "examples": "",
                }
            )
    pid_series = {
        row.get("presentation_id", ""): row.get("series", "")
        for row in load_csv_rows("analytics_output/meso_codes_deepseek.csv")
    }
    memberships = load_meso_memberships()
    for item in items:
        pids = set(memberships.get(item["code"], []))
        item["count"] = len(pids)
        item["zograf_count"] = sum(1 for pid in pids if "Zograf" in pid_series.get(pid, ""))
        item["roerich_count"] = sum(1 for pid in pids if "Roerich" in pid_series.get(pid, ""))
    items = [item for item in items if int(item.get("count") or 0) >= MIN_PUBLIC_MESO_PRESENTATIONS]
    items.sort(key=lambda item: (-item["count"], item["kind"], item["label"]))
    return items


def load_meso_memberships():
    memberships = defaultdict(list)
    for row in load_csv_rows("article/hypothesis_output/title_keyword_microseries_titles.csv"):
        code = row.get("microseries") or ""
        pid = row.get("presentation_id") or ""
        if code and pid:
            memberships[code].append(pid)
    for row in load_csv_rows("article/hypothesis_output/title_keyword_linguistics_subfield_titles.csv"):
        approach = row.get("approach") or ""
        pid = row.get("presentation_id") or ""
        if approach and pid:
            memberships[f"linguistics_{approach}"].append(pid)
    for row in load_csv_rows("analytics_output/meso_codes_deepseek.csv"):
        pid = row.get("presentation_id") or ""
        for code in (row.get("meso_codes") or "").split("|"):
            if not code:
                continue
            if code == "bengal_bhakti_modernity":
                for sub in ("bengal", "bhakti_vaishnava"):
                    if pid and pid not in memberships[sub]:
                        memberships[sub].append(pid)
            else:
                if pid and pid not in memberships[code]:
                    memberships[code].append(pid)
    reviewed_ids = set(CLASSIFICATION_OVERRIDES)
    for code in list(memberships):
        memberships[code] = [pid for pid in memberships[code] if pid not in reviewed_ids]
    for pid, review in CLASSIFICATION_OVERRIDES.items():
        for code in review.get("meso_codes", []):
            if pid not in memberships[code]:
                memberships[code].append(pid)
    return memberships


def attach_meso_codes(records):
    by_presentation = defaultdict(list)
    for code, pids in load_meso_memberships().items():
        for pid in pids:
            by_presentation[pid].append(code)
    for record in records:
        pid = clean_text(record.get("presentation_id") or "")
        record["meso_codes"] = list(dict.fromkeys(by_presentation.get(pid, [])))


@lru_cache(maxsize=1)
def meso_items_by_code():
    return {item["code"]: item for item in load_meso_index()}


def presentation_records_by_id(records):
    grouped = {}
    speakers = defaultdict(list)
    speaker_slugs = defaultdict(list)
    speaker_links = defaultdict(list)
    for record in records:
        pid = record.get("presentation_id")
        if not pid:
            continue
        if pid not in grouped:
            grouped[pid] = dict(record)
        speaker = record.get("speaker") or record.get("speaker_original")
        if speaker and speaker not in speakers[pid]:
            speakers[pid].append(speaker)
        slug = record.get("speaker_slug")
        if slug and slug not in speaker_slugs[pid]:
            speaker_slugs[pid].append(slug)
        link_key = (speaker or "", slug or "")
        if speaker and link_key not in {(item["name"], item.get("slug") or "") for item in speaker_links[pid]}:
            speaker_links[pid].append({"name": speaker, "slug": slug})
    for pid, record in grouped.items():
        if speakers[pid]:
            record["speaker"] = "; ".join(speakers[pid])
        if speaker_links[pid]:
            record["speaker_links"] = speaker_links[pid]
        if len(speaker_slugs[pid]) == 1:
            record["speaker_slug"] = speaker_slugs[pid][0]
        elif len(speaker_slugs[pid]) != 1:
            record["speaker_slug"] = None
    return grouped


def scholar_links_html(talk, depth=""):
    speaker_links = talk.get("speaker_links") or []
    if speaker_links:
        links = []
        for item in speaker_links:
            name = esc(item.get("name") or "")
            slug = item.get("slug")
            if slug:
                links.append(f'<a href="{profile_href(slug, depth)}">{name}</a>')
            elif name:
                links.append(name)
        if links:
            return "; ".join(links)

    speaker_slug = talk.get("speaker_slug")
    speaker = esc(talk.get("speaker") or talk.get("speaker_original") or "Unknown")
    return f'<a href="{profile_href(speaker_slug, depth)}">{speaker}</a>' if speaker_slug else speaker


def scholar_by_id(data):
    return {s["id"]: s for s in data.get("scholars", [])}


def talk_card(talk, depth=""):
    scholar_link = scholar_links_html(talk, depth)
    city = (talk.get("geography") or {}).get("ru")
    city_link = ""
    if city and city not in ("Не указана", "Not specified"):
        city_link = f' · <a href="{depth}{city_path(city)}">{esc(city)}</a>'
    theme = talk.get("theme") or {}
    theme_code = theme.get("code", "History")
    anchor = clean_text(talk.get("presentation_id") or "")
    anchor_attr = f' id="{esc(anchor)}"' if anchor else ""
    title_href = talk_deep_link(talk, depth)
    g_level, g_meta = gumilyov_meta(talk.get("gumilyov_scale"))
    gumilyov_link = f'<a href="{depth}{gumilyov_path(g_level)}">L{g_level} {esc(g_meta["short_ru"])}</a>'
    online_badge = '<span class="badge badge-online">Онлайн</span>' if talk.get("is_online") else ""
    items = meso_items_by_code()
    meso_links = [
        f'<a class="chip" href="{depth}{meso_path(code)}">{esc(items[code]["label"])}</a>'
        for code in talk.get("meso_codes", [])
        if code in items
    ]
    meso_html = chip_section("Мезоуровни", meso_links)
    videos = talk.get("videos") or []
    video_badge = '<span class="badge badge-video">Видео</span>' if videos else ""
    video_html = ""
    if videos:
        links = []
        for idx, video in enumerate(videos, start=1):
            label = "YouTube" if len(videos) == 1 else f"YouTube {idx}"
            links.append(f'<a href="{esc(video.get("url"))}">{esc(label)}</a>')
        video_html = f'<div class="meta">Сохранившаяся запись: {" · ".join(links)}</div>'
    return f"""
        <article class="talk"{anchor_attr}>
            <strong><a href="{esc(title_href)}">{esc(talk.get("title"))}</a></strong>{online_badge}{video_badge}
            <div class="meta">
                {scholar_link} · <a href="{depth}{conference_path(talk.get("series_key"), talk.get("year"))}">{esc(series_label(talk.get("series_key"), "ru"))} {esc(talk.get("year"))}</a>
                · <a href="{depth}{theme_path(theme_code)}">{esc(theme_label(theme_code, "ru"))}</a>
                · {gumilyov_link}{city_link}
            </div>
            {meso_html}
            {video_html}
        </article>
    """


def make_breadcrumbs(items):
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": index + 1,
                "name": label,
                "item": site_url(path),
            }
            for index, (label, path) in enumerate(items)
        ],
    }


def page_data(title, description, canonical_path, page_type="CollectionPage", extra=None):
    data = {
        "@context": "https://schema.org",
        "@type": page_type,
        "name": title,
        "description": description,
        "url": site_url(canonical_path),
        "isPartOf": {
            "@type": "WebSite",
            "name": SITE_NAME,
            "url": SITE_URL,
        },
        "dateModified": BUILD_DATE,
    }
    if extra:
        data.update(extra)
    return data


def generate_home_assets(data):
    summary = data.get("summary", {})
    citation = f"""cff-version: 1.2.0
message: "If you use this archive, please cite it."
title: "IndologyScholars: Russian Indological Research Archive — Zograf and Roerich Readings Conference Corpus (2004–2026)"
authors:
  - family-names: "Gasūns"
    given-names: "Mārcis"
    orcid: "https://orcid.org/0000-0003-4513-884X"
type: dataset
url: "{SITE_URL}"
repository-code: "https://github.com/gasyoun/IndologyScholars"
date-released: "{BUILD_DATE}"
version: "{RELEASE_VERSION}"
license: "CC-BY-4.0"
doi: "10.5281/zenodo.21360652"
identifiers:
  - identifier: "10.5281/zenodo.21360652"
    type: "doi"
    description: "Concept DOI (all versions) — preferred citation"
  - identifier: "10.5281/zenodo.21847873"
    type: "doi"
    description: "Version DOI for Zenodo-GitHub release v1.6.7 (2026-08-08; includes the 2026-07-17 analysis snapshot)"
abstract: "A curated relational archive of Zograf Readings and Roerich Readings conference programs, scholars, presentations, affiliations, cities, and thematic classifications."
keywords:
  - Indology
  - digital humanities
  - conference programs
  - Zograf Readings
  - Roerich Readings
"""
    write_text("CITATION.cff", citation)

    datapackage = {
        "profile": "data-package",
        "schema_version": DATA_SCHEMA_VERSION,
        "generated": BUILD_DATE,
        "build": {
            "source": "IndologyScholars",
            "pipeline_version": PIPELINE_VERSION,
            "generator": "generate_publication_pages.py",
        },
        "name": "indology-scholars",
        "title": SITE_NAME,
        "description": "Normalized archive of Russian Indological conference presentations and scholar profiles.",
        "homepage": SITE_URL,
        "created": BUILD_DATE,
        "licenses": [
            {"name": "Apache-2.0", "path": "LICENSE", "title": "Software License"},
            {"name": "CC-BY-4.0", "title": "Dataset License (Derived Metadata)", "path": "https://creativecommons.org/licenses/by/4.0/"}
        ],
        "rights": {
            "software_code": "Apache-2.0 for scripts, templates, and repository-native code.",
            "derived_metadata_exports": "CC-BY-4.0 for normalized metadata, derived CSV/JSON exports, and generated public pages unless a file states otherwise.",
            "source_program_cache": "Cached conference programmes, quoted snippets, and source images remain under their original rightsholders and are retained for verification.",
            "third_party_assets": "Bundled fonts, icons, and external source records keep their upstream licences or terms.",
        },
        "contributors": [{"title": AUTHOR_NAME, "role": "author"}],
        "keywords": ["Indology", "digital humanities", "conference archive"],
        "sources": [
            {"title": "Zograf Readings programs", "path": "html_cache/"},
            {"title": "Roerich Readings programs", "path": "html_cache/"},
        ],
        "stats": summary,
        "resources": [
            {
                "name": "site-data",
                "path": "site_data.json",
                "format": "js",
                "mediatype": "application/javascript",
                "description": "Browser payload with scholars, presentations, charts, and network data.",
                "schema": {
                    "fields": [
                        {"name": "schema_version", "type": "string"},
                        {"name": "generated", "type": "date"},
                        {"name": "summary", "type": "object"},
                        {"name": "scholars", "type": "array"},
                        {"name": "timeline", "type": "object"},
                    ]
                },
            },
            {
                "name": "database",
                "path": "conferences.db",
                "format": "sqlite",
                "mediatype": "application/vnd.sqlite3",
                "description": "Normalized SQLite database.",
            },
            {
                "name": "search-index",
                "path": "search-index.json",
                "format": "json",
                "mediatype": "application/json",
                "description": "Static search index for generated scholar and presentation pages.",
            },
            {
                "name": "data-quality-report",
                "path": "analytics_output/data_quality_report.json",
                "format": "json",
                "mediatype": "application/json",
                "description": "Machine-readable data quality checks and review samples.",
                "schema": {
                    "fields": [
                        {"name": "schema_version", "type": "string"},
                        {"name": "generated", "type": "date"},
                        {"name": "summary", "type": "object"},
                        {"name": "checks", "type": "array"},
                    ]
                },
            },
            {
                "name": "data-dictionary",
                "path": "data_dictionary.md",
                "format": "md",
                "mediatype": "text/markdown",
                "description": "Human-readable field guide for reusable CSV, JSON, SQLite, and generated publication outputs.",
            },
            {
                "name": "presentation-id-manifest",
                "path": "analytics_output/presentation_id_manifest.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Stable presentation ID manifest used to audit rebuild stability.",
                "schema": {
                    "fields": [
                        {"name": "presentation_id", "type": "string"},
                        {"name": "series", "type": "string"},
                        {"name": "year", "type": "integer"},
                        {"name": "event_id", "type": "string"},
                        {"name": "session_id", "type": "string"},
                        {"name": "title", "type": "string"},
                        {"name": "first_speaker", "type": "string"},
                        {"name": "all_speakers", "type": "string"},
                        {"name": "source_url", "type": "string"},
                        {"name": "source_snippet_hash", "type": "string"},
                        {"name": "stable_key_candidate", "type": "string"},
                    ]
                },
            },
            {
                "name": "id-stability-audit",
                "path": "analytics_output/id_stability_audit.json",
                "format": "json",
                "mediatype": "application/json",
                "description": "Machine-readable audit proving presentation IDs are stable across unchanged rebuilds.",
            },
            {
                "name": "field-provenance-biographical",
                "path": "analytics_output/field_provenance_biographical.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Field-level provenance for curated person names and life dates.",
            },
            {
                "name": "field-provenance-authority",
                "path": "analytics_output/field_provenance_authority.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Field-level provenance for external authority identifiers and organization records.",
            },
            {
                "name": "field-provenance-themes",
                "path": "analytics_output/field_provenance_themes.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Field-level provenance for generated presentation theme labels and review candidates.",
            },
            {
                "name": "renou-presentations",
                "path": "analytics_output/renou_presentations.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Presentation-level Renou state/register matches from conference titles and tags; a finding aid, not a final interpretation.",
            },
            {
                "name": "renou-presentation-matches",
                "path": "analytics_output/renou_presentation_matches.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Sparse Renou rule hits with matched terms, rule IDs, confidence labels, and presentation links.",
            },
            {
                "name": "renou-state-summary",
                "path": "analytics_output/renou_state_summary.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Main-site conference presentation counts by Renou I-V state axis.",
            },
            {
                "name": "renou-register-summary",
                "path": "analytics_output/renou_register_summary.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Main-site conference presentation counts by Renou register lattice.",
            },
            {
                "name": "renou-cross-site-state-comparison",
                "path": "analytics_output/renou_cross_site_state_comparison.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Comparison of main-site conference presentation counts and INDOLOGY archive message/thread counts by Renou I-V state code.",
            },
            {
                "name": "renou-cross-site-register-comparison",
                "path": "analytics_output/renou_cross_site_register_comparison.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Comparison of main-site conference presentation counts and INDOLOGY archive message/thread counts by Renou register code.",
            },
            {
                "name": "verified-affiliation-spans",
                "path": "curation/verified_affiliation_spans.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Dated source-backed institutional trajectories used for public affiliation normalization.",
            },
            {
                "name": "eastern-faculty-alumni",
                "path": "curation/eastern_faculty_alumni.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Curated candidate filter for SPbU Oriental Faculty alumni; rows marked needs_source require external confirmation before strong claims.",
            },
            {
                "name": "classification-reliability-sample",
                "path": "analytics_output/classification_reliability_sample.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Deterministic stratified sample and manual-override records for classification reliability review.",
                "schema": {
                    "fields": [
                        {"name": "presentation_id", "type": "string"},
                        {"name": "year", "type": "integer"},
                        {"name": "series", "type": "string"},
                        {"name": "title", "type": "string"},
                        {"name": "theme_l1", "type": "string"},
                        {"name": "period_l2", "type": "string"},
                        {"name": "argument_level", "type": "integer", "description": "Argument-scale level 1-3; canonical name."},
                        {"name": "gumilyov_level", "type": "integer", "description": "Legacy alias of argument_level, retained for backward compatibility."},
                        {"name": "meso_codes", "type": "string"},
                        {"name": "confidence", "type": "number"},
                        {"name": "review_bucket", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "selection_reason", "type": "string"},
                        {"name": "model_rationale", "type": "string"},
                        {"name": "override_reason", "type": "string"},
                    ]
                },
            },
            {
                "name": "human-review-index",
                "path": "analytics_output/human_review_index.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Unified curator-facing index of open manual review items across authority IDs, RINC/OpenAlex/Wikipedia candidates, identity, classification, spacetime, affiliation, lineage, and data-quality queues.",
                "schema": {
                    "fields": [
                        {"name": "domain", "type": "string"},
                        {"name": "priority", "type": "integer"},
                        {"name": "source_file", "type": "string"},
                        {"name": "source_row", "type": "integer"},
                        {"name": "record_id", "type": "string"},
                        {"name": "label", "type": "string"},
                        {"name": "status", "type": "string"},
                        {"name": "reason", "type": "string"},
                        {"name": "evidence_url", "type": "string"},
                        {"name": "reviewer", "type": "string"},
                        {"name": "checked_at", "type": "date"},
                        {"name": "note", "type": "string"},
                    ]
                },
            },
            {
                "name": "human-review-summary",
                "path": "analytics_output/human_review_summary.json",
                "format": "json",
                "mediatype": "application/json",
                "description": "Summary counts by domain and source file for the unified human-review index.",
            },
            {
                "name": "scientometrics-guardrails",
                "path": "analytics_output/scientometrics_guardrails.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Index of the eight scientometrics and sociology-of-science guardrail outputs.",
                "schema": {
                    "fields": [
                        {"name": "guardrail_id", "type": "string"},
                        {"name": "title", "type": "string"},
                        {"name": "output_path", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "why_it_matters", "type": "string"},
                        {"name": "next_human_action", "type": "string"},
                        {"name": "source_anchor", "type": "string"},
                    ]
                },
            },
            {
                "name": "scientometrics-guardrails-summary",
                "path": "analytics_output/scientometrics_guardrails_summary.json",
                "format": "json",
                "mediatype": "application/json",
                "description": "Summary counts for the scientometrics guardrail package.",
            },
            {
                "name": "scientometrics-claim-registry",
                "path": "analytics_output/scientometrics_claim_registry.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Allowed claim families, required evidence, and forbidden overclaims for responsible interpretation.",
                "schema": {
                    "fields": [
                        {"name": "claim_id", "type": "string"},
                        {"name": "claim_family", "type": "string"},
                        {"name": "allowed_claim", "type": "string"},
                        {"name": "allowed_scope", "type": "string"},
                        {"name": "required_evidence", "type": "string"},
                        {"name": "forbidden_overclaim", "type": "string"},
                        {"name": "minimum_review_artifact", "type": "string"},
                        {"name": "review_status", "type": "string"},
                    ]
                },
            },
            {
                "name": "coverage-bias-audit",
                "path": "analytics_output/coverage_bias_audit.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Per-source authority and index coverage audit for ORCID, Wikidata, VIAF, OpenAlex, Wikipedia, RINC/eLIBRARY, Google Scholar, official URLs, and any external ID.",
                "schema": {
                    "fields": [
                        {"name": "source", "type": "string"},
                        {"name": "source_label", "type": "string"},
                        {"name": "covered_persons", "type": "integer"},
                        {"name": "total_persons", "type": "integer"},
                        {"name": "coverage_share", "type": "number"},
                        {"name": "high_activity_missing_persons", "type": "integer"},
                        {"name": "high_activity_threshold", "type": "integer"},
                        {"name": "interpretation", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "review_action", "type": "string"},
                    ]
                },
            },
            {
                "name": "negative-evidence-log",
                "path": "analytics_output/negative_evidence_log.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Reviewable no-hit and rejected-filter evidence for identity matching.",
                "schema": {
                    "fields": [
                        {"name": "evidence_id", "type": "string"},
                        {"name": "source_file", "type": "string"},
                        {"name": "source_row", "type": "integer"},
                        {"name": "source_system", "type": "string"},
                        {"name": "person_id", "type": "string"},
                        {"name": "label", "type": "string"},
                        {"name": "candidate_or_query", "type": "string"},
                        {"name": "negative_signal", "type": "string"},
                        {"name": "reason", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "reviewer", "type": "string"},
                        {"name": "checked_at", "type": "date"},
                        {"name": "note", "type": "string"},
                    ]
                },
            },
            {
                "name": "conference-role-taxonomy",
                "path": "analytics_output/conference_role_taxonomy.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Conference-program role taxonomy for presenter, chair, organizer, committee, invited, editorial, memorial, and discussant claims.",
                "schema": {
                    "fields": [
                        {"name": "role_code", "type": "string"},
                        {"name": "role_label", "type": "string"},
                        {"name": "role_definition", "type": "string"},
                        {"name": "possible_source_fields", "type": "string"},
                        {"name": "public_claim_allowed", "type": "string"},
                        {"name": "credit_mapping", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "notes", "type": "string"},
                    ]
                },
            },
            {
                "name": "event-ecology-audit",
                "path": "analytics_output/event_ecology_audit.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Event/session/venue/format/media coverage audit for conference ecology.",
                "schema": {
                    "fields": [
                        {"name": "dimension", "type": "string"},
                        {"name": "observed_count", "type": "integer"},
                        {"name": "total_count", "type": "integer"},
                        {"name": "coverage_share", "type": "number"},
                        {"name": "evidence_source", "type": "string"},
                        {"name": "interpretation", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "review_action", "type": "string"},
                    ]
                },
            },
            {
                "name": "network-robustness-checks",
                "path": "analytics_output/network_robustness_checks.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Typed network-model sensitivity checks and forbidden-inference rules.",
                "schema": {
                    "fields": [
                        {"name": "check_id", "type": "string"},
                        {"name": "network_model", "type": "string"},
                        {"name": "edge_types_included", "type": "string"},
                        {"name": "node_scope", "type": "string"},
                        {"name": "question_supported", "type": "string"},
                        {"name": "required_sensitivity_check", "type": "string"},
                        {"name": "current_edge_count", "type": "integer"},
                        {"name": "current_node_count", "type": "integer"},
                        {"name": "review_status", "type": "string"},
                        {"name": "forbidden_inference", "type": "string"},
                        {"name": "note", "type": "string"},
                    ]
                },
            },
            {
                "name": "inter-rater-reliability-plan",
                "path": "analytics_output/inter_rater_reliability_plan.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Double-coding plan and minimum reliability rules for classification-dependent claims.",
                "schema": {
                    "fields": [
                        {"name": "sample_id", "type": "string"},
                        {"name": "classification_layer", "type": "string"},
                        {"name": "sample_file", "type": "string"},
                        {"name": "sample_rows", "type": "integer"},
                        {"name": "queued_rows", "type": "integer"},
                        {"name": "manual_override_rows", "type": "integer"},
                        {"name": "primary_metric", "type": "string"},
                        {"name": "minimum_pass_rule", "type": "string"},
                        {"name": "current_status", "type": "string"},
                        {"name": "review_action", "type": "string"},
                        {"name": "review_status", "type": "string"},
                    ]
                },
            },
            {
                "name": "fair-reuse-maturity-audit",
                "path": "analytics_output/fair_reuse_maturity_audit.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "FAIR and reuse maturity evidence checklist for releases.",
                "schema": {
                    "fields": [
                        {"name": "fair_id", "type": "string"},
                        {"name": "principle", "type": "string"},
                        {"name": "criterion", "type": "string"},
                        {"name": "evidence_path", "type": "string"},
                        {"name": "evidence_status", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "action", "type": "string"},
                    ]
                },
            },
            {
                "name": "network-nodes",
                "path": "analytics_output/network_nodes.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Typed nodes for person, event, organization, and theme network analysis.",
                "schema": {
                    "fields": [
                        {"name": "node_id", "type": "string"},
                        {"name": "node_type", "type": "string"},
                        {"name": "label", "type": "string"},
                        {"name": "local_id", "type": "string"},
                        {"name": "weight", "type": "integer"},
                    ]
                },
            },
            {
                "name": "network-edges",
                "path": "analytics_output/network_edges.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Weighted network edges with explicit relation type, year, and conference series.",
                "schema": {
                    "fields": [
                        {"name": "source", "type": "string"},
                        {"name": "target", "type": "string"},
                        {"name": "edge_type", "type": "string"},
                        {"name": "year", "type": "integer"},
                        {"name": "series", "type": "string"},
                        {"name": "weight", "type": "integer"},
                    ]
                },
            },
            {
                "name": "coauthorship-review",
                "path": "analytics_output/coauthorship_review.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Human-review queue for source-backed multi-person presentation lines before treating them as coauthorship.",
                "schema": {
                    "fields": [
                        {"name": "presentation_id", "type": "string"},
                        {"name": "year", "type": "integer"},
                        {"name": "series", "type": "string"},
                        {"name": "title", "type": "string"},
                        {"name": "people", "type": "string"},
                        {"name": "source_snippet", "type": "string"},
                        {"name": "source_url", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "human_action", "type": "string"},
                    ]
                },
            },
            {
                "name": "senior-absence-audit",
                "path": "analytics_output/senior_absence_audit.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Review queue for frequent senior-generation participants absent after 2022 or from the 2026 programme.",
                "schema": {
                    "fields": [
                        {"name": "cohort", "type": "string"},
                        {"name": "person_id", "type": "string"},
                        {"name": "display_name", "type": "string"},
                        {"name": "birth_year", "type": "integer"},
                        {"name": "first_year", "type": "integer"},
                        {"name": "last_year", "type": "integer"},
                        {"name": "talks_before_threshold", "type": "integer"},
                        {"name": "talks_after_threshold", "type": "integer"},
                        {"name": "living_status_basis", "type": "string"},
                        {"name": "review_status", "type": "string"},
                        {"name": "interpretation_note", "type": "string"},
                    ]
                },
            },
            {
                "name": "senior-biographical-verification",
                "path": "curation/senior_biographical_verification.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Curated external sources used to check biographical alternatives for senior-generation absence rows.",
                "schema": {
                    "fields": [
                        {"name": "person_id", "type": "string"},
                        {"name": "display_name", "type": "string"},
                        {"name": "cohort_scope", "type": "string"},
                        {"name": "external_status", "type": "string"},
                        {"name": "source_title", "type": "string"},
                        {"name": "source_url", "type": "string"},
                        {"name": "source_date", "type": "date"},
                        {"name": "checked_at", "type": "date"},
                        {"name": "interpretation_note", "type": "string"},
                    ]
                },
            },
            {
                "name": "known-relationships",
                "path": "curation/known_relationships.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Curated review table for known relationships not always visible from conference-network sources.",
                "schema": {
                    "fields": [
                        {"name": "relation_id", "type": "string"},
                        {"name": "source_person_id", "type": "string"},
                        {"name": "source_name", "type": "string"},
                        {"name": "target_person_id", "type": "string"},
                        {"name": "target_name", "type": "string"},
                        {"name": "relation_type", "type": "string"},
                        {"name": "relation_label_ru", "type": "string"},
                        {"name": "relation_label_en", "type": "string"},
                        {"name": "direction", "type": "string"},
                        {"name": "certainty", "type": "string"},
                        {"name": "temporal", "type": "string"},
                        {"name": "status", "type": "string"},
                        {"name": "source_note", "type": "string"},
                        {"name": "source_url", "type": "string"},
                        {"name": "added_at", "type": "date"},
                        {"name": "updated_at", "type": "date"},
                    ]
                },
            },
            {
                "name": "presentation-person-exclusions",
                "path": "curation/presentation_person_exclusions.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Curated removals of machine-parsed presentation-person links after human review.",
                "schema": {
                    "fields": [
                        {"name": "presentation_id", "type": "string"},
                        {"name": "person_id", "type": "string"},
                        {"name": "role", "type": "string"},
                        {"name": "status", "type": "string"},
                        {"name": "reason", "type": "string"},
                        {"name": "source_url", "type": "string"},
                        {"name": "reviewed_by", "type": "string"},
                        {"name": "review_date", "type": "date"},
                    ]
                },
            },
            {
                "name": "publication-file-manifest",
                "path": "analytics_output/publication_file_manifest.csv",
                "format": "csv",
                "mediatype": "text/csv",
                "description": "Generated publication file manifest with byte sizes and SHA-256 checksums.",
                "schema": {
                    "fields": [
                        {"name": "path", "type": "string"},
                        {"name": "size_bytes", "type": "integer"},
                        {"name": "sha256", "type": "string"},
                    ]
                },
            },
            {
                "name": "analytics",
                "path": "analytics_output/",
                "format": "csv",
                "description": "Derived analytical CSV exports.",
            },
        ],
    }
    write_text("datapackage.json", json.dumps(datapackage, ensure_ascii=False, indent=2))

    robots = f"""User-agent: Yandex
Host: gasyoun.github.io
Clean-param: search&sort&page&filter /IndologyScholars/

User-agent: *
Allow: /

Sitemap: {site_url('sitemap.xml')}
"""
    write_text("robots.txt", robots)

    manifest = {
        "name": SITE_NAME,
        "short_name": "IndologyScholars",
        "id": "/IndologyScholars/",
        "start_url": "/IndologyScholars/",
        "scope": "/IndologyScholars/",
        "lang": "ru",
        "display": "standalone",
        "background_color": "#0a0e1a",
        "theme_color": "#0a0e1a",
        "icons": [
            {"src": "/IndologyScholars/assets/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/IndologyScholars/assets/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "/IndologyScholars/assets/favicon.svg", "sizes": "any", "type": "image/svg+xml"},
        ],
    }
    write_text("site.webmanifest", json.dumps(manifest, ensure_ascii=False, indent=2))

    favicon = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="12" fill="#0a0e1a"/>
<path d="M14 44h36M18 38h28M22 18h20v20H22z" fill="none" stroke="#c4b5fd" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
<path d="M25 25h14M25 31h10" stroke="#ec4899" stroke-width="3" stroke-linecap="round"/>
</svg>
"""
    write_text("assets/favicon.svg", favicon)
    write_app_icon("assets/icon-192.png", 192)
    write_app_icon("assets/icon-512.png", 512)
    write_app_icon("assets/apple-touch-icon.png", 180)
    write_og_image("assets/og-image.png")


def write_app_icon(path, size):
    if Path(path).exists():
        return
    background = (10, 14, 26)
    lavender = (196, 181, 253)
    pink = (236, 72, 153)
    line_width = max(2, round(size * 4 / 64))
    accent_width = max(2, round(size * 3 / 64))

    def scale(value):
        return round(size * value / 64)

    def near(value, target, width):
        return abs(value - target) <= width / 2

    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            color = background
            book_outline = (
                (scale(22) <= x <= scale(42) and (near(y, scale(18), line_width) or near(y, scale(38), line_width)))
                or (scale(18) <= y <= scale(38) and (near(x, scale(22), line_width) or near(x, scale(42), line_width)))
                or (scale(18) <= x <= scale(46) and near(y, scale(38), line_width))
                or (scale(14) <= x <= scale(50) and near(y, scale(44), line_width))
            )
            accent = (
                (scale(25) <= x <= scale(39) and near(y, scale(25), accent_width))
                or (scale(25) <= x <= scale(35) and near(y, scale(31), accent_width))
            )
            if book_outline:
                color = lavender
            if accent:
                color = pink
            row.extend(color)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    write_bytes(path, png)


def write_og_image(path):
    if Path(path).exists():
        return
    width, height = 1200, 630
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            rx = x / max(width - 1, 1)
            ry = y / max(height - 1, 1)
            glow = max(0, 1 - (((rx - 0.25) ** 2 + (ry - 0.25) ** 2) ** 0.5) * 2.5)
            glow2 = max(0, 1 - (((rx - 0.78) ** 2 + (ry - 0.72) ** 2) ** 0.5) * 2.3)
            line = 0.08 if abs((x + y) % 180) < 3 else 0
            r = int(10 + 110 * glow + 70 * glow2 + 35 * line)
            g = int(14 + 60 * glow + 24 * glow2 + 15 * line)
            b = int(26 + 165 * glow + 130 * glow2 + 70 * line)
            row.extend((min(r, 255), min(g, 255), min(b, 255)))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    write_bytes(path, png)


def generate_search(data, records):
    index = []
    for scholar in data.get("scholars", []):
        talks = scholar.get("talks", [])
        index.append(
            {
                "type": "Scholar",
                "title": scholar.get("full_name_ru") or scholar.get("name"),
                "url": f"s/{scholar['url_slug']}.html",
                "text": " ".join(
                    [
                        scholar.get("full_name_en") or "",
                        scholar.get("original_fullname") or "",
                        scholar.get("name") or "",
                        " ".join(scholar.get("all_affiliations") or []),
                        " ".join(t.get("title") or "" for t in talks),
                    ]
                ),
            }
        )
    for talk in presentation_records_by_id(records).values():
        pid = clean_text(talk.get("presentation_id") or "")
        talk_url = presentation_path(pid) if pid else conference_path(talk.get("series_key"), talk.get("year"))
        video_status = "Видео" if talk.get("videos") else ""
        index.append(
            {
                "type": "Presentation",
                "title": talk.get("title"),
                "url": talk_url,
                "meta": " · ".join(filter(None, [
                    f"{series_label(talk.get('series_key'), 'ru')} {talk.get('year')}",
                    talk.get("speaker") or "",
                    video_status,
                ])),
                "text": " ".join([
                    talk.get("title") or "",
                    talk.get("speaker") or "",
                    talk.get("affiliation") or "",
                    theme_label((talk.get("theme") or {}).get("code"), "ru"),
                    GUMILYOV_LEVELS[gumilyov_meta(talk.get("gumilyov_scale"))[0]]["ru"],
                    series_label(talk.get("series_key"), "ru"),
                    str(talk.get("year") or ""),
                    (talk.get("geography") or {}).get("ru") or "",
                    video_status,
                ]),
            }
        )
    for code, topic in NAMED_TOPICS.items():
        index.append(
            {
                "type": "Topic",
                "title": topic["title"],
                "url": topic_path(code),
                "meta": "Именной сюжет",
                "text": " ".join([topic["description"], *topic["aliases"]]),
            }
        )
    index.append(
        {
            "type": "Generation",
            "title": "Поколения индологов",
            "url": generations_path(),
            "meta": "Когорты по году рождения",
            "text": "Васильков Толчельников поколения возраст год рождения старшее младшее когорта",
        }
    )
    index.append(
        {
            "type": "Method",
            "title": "Критерии классификации докладов",
            "url": "classification-criteria.html",
            "meta": "Рубрики, мезоуровни и L1-L3",
            "text": "классификация рубрика мезоуровень Гумилев L1 L2 L3 микроуровень масштаб аргументации",
        }
    )
    index.append(
        {
            "type": "Keyword",
            "title": "Ключевые слова",
            "url": "keywords/",
            "meta": "Статистика ключевых слов",
            "text": "ключевые слова статистика заголовки докладов частотность термины",
        }
    )
    index.append(
        {
            "type": "Method",
            "title": "Аудит ключевых слов",
            "url": "keywords/review.html",
            "meta": "Публичные и скрытые ключевые слова",
            "text": "аудит ключевые слова стоп-лист фильтр шум служебные слова предметные термины",
        }
    )
    index.append(
        {
            "type": "Presentation",
            "title": "Отметки слушателя по докладам",
            "url": "voting.html",
            "meta": "Локальное голосование по докладам",
            "text": "голосование доклады что слушали что понравилось посещение сессии экспорт csv json",
        }
    )
    index.append(
        {
            "type": "Method",
            "title": "Известные внесетевые связи",
            "url": "known-relationships.html",
            "meta": "Кураторский слой связей",
            "text": "известные связи научный руководитель ученик учитель супруг супруга семейные связи работа кураторская проверка внесетевые отношения Востфак",
        }
    )
    index.append(
        {
            "type": "Method",
            "title": "Индологи вне программы чтений",
            "url": "indologists.html",
            "meta": "Реестр неучастников",
            "text": "индологи реестр неучастники вне программы русскоязычные санскритологи википедия wikidata годы жизни сфера роль аффилиация",
        }
    )
    index.append(
        {
            "type": "Dataset",
            "title": "INDOLOGY-L Archive Atlas",
            "url": "IndologyArchive/",
            "meta": "Standalone mailing-list archive atlas",
            "text": "INDOLOGY-L mailing list archive atlas pipermail metadata topics threads reply network author normalization curation dashboard search data dictionary datapackage citation",
        }
    )
    for level, meta in GUMILYOV_LEVELS.items():
        index.append(
            {
                "type": "Gumilyov",
                "title": f"L{level} {meta['ru']}",
                "url": gumilyov_path(level),
                "text": " ".join([meta["ru"], meta["en"], meta["short_ru"], meta["description"]]),
            }
        )
    for row in load_youtube_rows():
        year = clean_text(row.get("year") or "")
        index.append(
            {
                "type": "Video",
                "title": row.get("video_title") or row.get("video_url"),
                "url": videos_year_path(year) if year else "videos/",
                "text": " ".join([row.get("playlist_label") or "", row.get("video_title") or "", row.get("video_url") or "", year]),
            }
        )
    for item in load_meso_index():
        index.append(
            {
                "type": "Meso-level",
                "title": item["label"],
                "url": meso_path(item["code"]),
                "text": " ".join([item.get("kind") or "", item.get("top_terms") or "", item.get("distribution") or "", item.get("examples") or ""]),
            }
        )
    index.append(
        {
            "type": "Finding",
            "title": "Главные выводы статьи",
            "url": "findings/",
            "text": " ".join(
                [
                    "пересечение 38 вместо 104",
                    "микрокейс G1 G2 G3 Гумилев",
                    "видеозаписи YouTube",
                    "тематическая асимметрия Зографские Рериховские",
                    "городские метки аффилиации источник",
                    "слабая межплощадочная проницаемость",
                ]
            ),
        }
    )
    write_text("search-index.json", json.dumps(index, ensure_ascii=False, separators=(",", ":")))

    body = _JINJA_ENV.get_template('search_body.html').render()
    write_text(
        "search.html",
        page_shell(
            "Поиск по архиву",
            "Поиск по авторам, докладам, организациям, городам, рубрикам и мезоуровням.",
            "search.html",
            body,
            page_data("Поиск по архиву", "Статический поиск по страницам архива.", "search.html", "SearchResultsPage"),
        ),
    )


def generate_keyword_stats_page(records):
    records_by_id = presentation_records_by_id(records)
    counts = Counter()
    series_counts = defaultdict(Counter)
    examples = defaultdict(list)
    l1_counts = defaultdict(Counter)
    audit_counts = Counter()
    audit_series_counts = defaultdict(Counter)
    audit_examples = defaultdict(list)
    audit_reasons = {}
    talks_with_public_keywords = set()

    for talk in records_by_id.values():
        pid = clean_text(talk.get("presentation_id") or "")
        series_key = talk.get("series_key") or talk.get("series") or ""
        l1_code = (talk.get("theme") or {}).get("code", "")
        seen_public = set()
        seen_audit = set()
        for raw_tag in talk.get("tags") or []:
            tag, keep, reason = keyword_filter_decision(raw_tag)
            if not tag or tag in seen_audit:
                continue
            seen_audit.add(tag)
            audit_counts[tag] += 1
            audit_series_counts[tag][series_key] += 1
            audit_reasons[tag] = reason
            if len(audit_examples[tag]) < 4:
                audit_examples[tag].append(pid)
            if keep and tag not in seen_public:
                seen_public.add(tag)
                counts[tag] += 1
                series_counts[tag][series_key] += 1
                talks_with_public_keywords.add(pid)
                if l1_code:
                    l1_counts[tag][l1_code] += 1
                if len(examples[tag]) < 4:
                    examples[tag].append(pid)

    rows = []
    for tag, count in counts.most_common():
        zograf_count = series_counts[tag].get("Zograf", 0) + series_counts[tag].get("Zograf Readings", 0)
        roerich_count = series_counts[tag].get("Roerich", 0) + series_counts[tag].get("Roerich Readings", 0)
        top_l1 = l1_counts[tag].most_common(1)
        top_l1_code = top_l1[0][0] if top_l1 else ""
        example_links = []
        for pid in examples[tag]:
            talk = records_by_id.get(pid)
            if talk:
                example_links.append(f'<a href="../{presentation_path(pid)}">{esc(talk.get("title"))}</a>')
        rows.append(
            {
                "keyword": tag,
                "presentations": count,
                "zograf": zograf_count,
                "roerich": roerich_count,
                "top_l1": top_l1_code,
                "examples": " | ".join(clean_text((records_by_id.get(pid) or {}).get("title") or "") for pid in examples[tag]),
                "html": (
                    f'<article class="talk" data-keyword="{esc(tag)}" data-count="{count}"'
                    f' data-zograf="{zograf_count}" data-roerich="{roerich_count}" data-l1="{esc(top_l1_code)}">'
                    f'<strong><span class="kw-click" style="cursor:pointer;color:var(--accent);">'
                    f'{esc(public_keyword_label(tag))}</span></strong>'
                    f'<div class="meta">{talks_count_label(count)} · Зограф: {zograf_count} · Рерих: {roerich_count}</div>'
                    f'<div class="meta kw-examples">{" · ".join(example_links)}</div></article>'
                ),
            }
        )

    # Build JSON data for client-side filtering
    import json as _json
    kw_data = []
    for row in rows:
        kw_data.append({
            "k": row["keyword"],
            "c": row["presentations"],
            "z": row["zograf"],
            "r": row["roerich"],
            "l1": row.get("top_l1", ""),
        })
    kw_json = _json.dumps(kw_data, ensure_ascii=False)

    with open("analytics_output/keyword_stats.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["keyword", "presentations", "zograf", "roerich", "examples"], lineterminator="\n")
        writer.writeheader()
        writer.writerows({key: row[key] for key in writer.fieldnames} for row in rows)

    audit_rows = []
    for tag, count in sorted(audit_counts.items(), key=lambda item: (-item[1], item[0])):
        zograf_count = audit_series_counts[tag].get("Zograf", 0) + audit_series_counts[tag].get("Zograf Readings", 0)
        roerich_count = audit_series_counts[tag].get("Roerich", 0) + audit_series_counts[tag].get("Roerich Readings", 0)
        keep = tag in counts
        audit_rows.append(
            {
                "keyword": tag,
                "label": public_keyword_label(tag),
                "status": "public" if keep else "hidden",
                "reason": "предметный термин" if keep else audit_reasons.get(tag, "скрыто фильтром"),
                "presentations": count,
                "zograf": zograf_count,
                "roerich": roerich_count,
                "examples": " | ".join(clean_text((records_by_id.get(pid) or {}).get("title") or "") for pid in audit_examples[tag]),
            }
        )

    with open("analytics_output/keyword_filter_audit.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["keyword", "label", "status", "reason", "presentations", "zograf", "roerich", "examples"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(audit_rows)

    top_links = [
        f'<a class="chip" href="{esc(search_path(row["keyword"], "../"))}">{esc(public_keyword_label(row["keyword"]))} · {row["presentations"]}</a>'
        for row in rows[:30]
    ]
    hidden_rows = [row for row in audit_rows if row["status"] == "hidden"]
    hidden_links = [
        f'<span class="chip">{esc(row["label"])} · {esc(row["presentations"])} <span class="meta">({esc(row["reason"])})</span></span>'
        for row in hidden_rows[:30]
    ]
    audit_public_rows = [row for row in audit_rows if row["status"] == "public"]
    audit_public_html = "".join(
        f'<article class="talk"><strong><a href="{esc(search_path(row["keyword"], "../"))}">{esc(row["label"])}</a></strong>'
        f'<div class="meta">{esc(row["presentations"])} докладов · Зограф: {esc(row["zograf"])} · Рерих: {esc(row["roerich"])}</div>'
        f'<div class="meta">{esc(row["examples"])}</div></article>'
        for row in audit_public_rows[:120]
    )
    audit_hidden_html = "".join(
        f'<article class="talk"><strong>{esc(row["label"])}</strong>'
        f'<div class="meta">{esc(row["presentations"])} докладов · {esc(row["reason"])}</div>'
        f'<div class="meta">{esc(row["examples"])}</div></article>'
        for row in hidden_rows[:120]
    )
    # Collect distinct L1 codes for filter dropdown
    l1_options = sorted(set(row.get("top_l1", "") for row in rows if row.get("top_l1")))

    body = _JINJA_ENV.get_template(
        'keyword_stats_body.html'
    ).render(
        v000=(str(len(rows))),
        v001=(str(len(talks_with_public_keywords))),
        v002=(str(len(hidden_rows))),
        v003=(str(''.join(f'<option value="{esc(c)}">{esc(c)}</option>' for c in l1_options))),
        v004=(str(chip_section("Топ-30 частотных слов", top_links))),
        v005=(str(''.join(row["html"] for row in rows))),
        v006=(str(kw_json))
    )
    write_text(
        "keywords/index.html",
        page_shell(
            f"Ключевые слова | {SITE_NAME}",
            "Сводная статистика ключевых слов докладов.",
            "keywords/",
            body,
            [page_data("Ключевые слова", "Сводная статистика ключевых слов докладов.", "keywords/"), make_breadcrumbs([("Главная", ""), ("Ключевые слова", "keywords/")])],
        ),
    )

    audit_body = f"""
        <header>
            <h1>Аудит ключевых слов</h1>
            <p>Проверочный слой для редактора: какие слова показаны в публичных списках, а какие скрыты как служебные, слишком общие или уже представленные другими фасетками.</p>
        </header>
        <section class="grid">
            <article class="card"><strong>Публичные термины</strong><div class="metric">{len(audit_public_rows)}</div></article>
            <article class="card"><strong>Скрытые слова</strong><div class="metric">{len(hidden_rows)}</div></article>
            <article class="card"><strong>Стоп-лист</strong><div class="metric">{len(KEYWORD_STOPLIST)}</div><div class="meta">редактируется в keyword_filtering.py</div></article>
        </section>
        {chip_section("Скрыто чаще всего", hidden_links)}
        <section class="link-block">
            <strong>Выгрузки</strong>
            <div class="chip-list"><a class="chip" href="../analytics_output/keyword_stats.csv">keyword_stats.csv</a><a class="chip" href="../analytics_output/keyword_filter_audit.csv">keyword_filter_audit.csv</a></div>
        </section>
        <h2>Публичные предметные слова</h2>
        <section class="list">{audit_public_html}</section>
        <h2>Скрытые слова для ручной проверки</h2>
        <section class="list">{audit_hidden_html}</section>
    """
    write_text(
        "keywords/review.html",
        page_shell(
            f"Аудит ключевых слов | {SITE_NAME}",
            "Проверочная страница публичных и скрытых ключевых слов корпуса.",
            "keywords/review.html",
            audit_body,
            [page_data("Аудит ключевых слов", "Публичные и скрытые ключевые слова корпуса.", "keywords/review.html"), make_breadcrumbs([("Главная", ""), ("Ключевые слова", "keywords/"), ("Аудит", "keywords/review.html")])],
        ),
    )


def generate_keyword_visualisations_page(records):
    """Generate interactive keyword visualisations gallery page."""
    records_by_id = presentation_records_by_id(records)
    counts = Counter()
    examples = defaultdict(list)
    l1_counts = defaultdict(Counter)
    # Collect talk-level keyword data for visualisations
    keyword_timeline = defaultdict(lambda: defaultdict(int))  # keyword → year → count
    keyword_series = defaultdict(lambda: defaultdict(int))     # keyword → series → count

    for talk in records_by_id.values():
        year = talk.get("year") or 0
        series_key = talk.get("series_key") or talk.get("series") or ""
        l1_code = (talk.get("theme") or {}).get("code", "")
        seen = set()
        for raw_tag in talk.get("tags") or []:
            tag, keep, reason = keyword_filter_decision(raw_tag)
            if not keep or not tag or tag in seen:
                continue
            seen.add(tag)
            counts[tag] += 1
            keyword_timeline[tag][year] += 1
            keyword_series[tag][series_key] += 1
            if l1_code:
                l1_counts[tag][l1_code] += 1
            if len(examples[tag]) < 3:
                examples[tag].append(talk.get("title") or "")

    # Top keywords for charts
    top_keywords = [kw for kw, _ in counts.most_common(50)]

    # Build diverging bar data (Zograf vs Roerich)
    diverging_data = []
    for kw in top_keywords[:25]:
        z = keyword_series[kw].get("Zograf", 0) + keyword_series[kw].get("Zograf Readings", 0)
        r = keyword_series[kw].get("Roerich", 0) + keyword_series[kw].get("Roerich Readings", 0)
        if z + r >= 3:
            diverging_data.append({"keyword": kw, "zograf": z, "roerich": r, "diff": z - r})

    # Build timeline data for bump chart
    years = sorted(set(y for tl in keyword_timeline.values() for y in tl if 2004 <= y <= 2026))
    bump_data = []
    for kw in top_keywords[:20]:
        points = []
        for y in years:
            cnt = keyword_timeline[kw].get(y, 0)
            if cnt:
                points.append([y, cnt])
        if len(points) >= 2:
            bump_data.append({"keyword": kw, "points": points, "total": counts.get(kw, 0)})

    import json as _json

    body = _JINJA_ENV.get_template(
        'keyword_visualisations_body.html'
    ).render(
        v000=(str(_json.dumps(diverging_data, ensure_ascii=False))),
        v001=(str(_json.dumps(bump_data, ensure_ascii=False))),
        v002=(str(_json.dumps([kw for kw, _ in counts.most_common(60)], ensure_ascii=False)))
    )

    write_text(
        "keywords/visualisations.html",
        page_shell(
            f"Визуализации ключевых слов | {SITE_NAME}",
            "Галерея визуализаций: тренды, контраст площадок и сеть со-встречаемости ключевых слов.",
            "keywords/visualisations.html",
            body,
            [page_data("Визуализации ключевых слов", "Галерея визуализаций ключевых слов.", "keywords/visualisations.html"),
             make_breadcrumbs([("Главная", ""), ("Ключевые слова", "keywords/"), ("Визуализации", "keywords/visualisations.html")])],
        ),
    )


def generate_gender_page():
    scholars = load_site_data().get("scholars", [])
    women_all = sum(1 for s in scholars if s.get("gender") == "F")
    men_all = sum(1 for s in scholars if s.get("gender") == "M")
    unknown_all = len(scholars) - women_all - men_all
    known = women_all + men_all or 1

    # Participation counts by year, clustered by scholar (one gender, k talks).
    year_gender = defaultdict(lambda: {"F": 0, "M": 0})
    year_clusters = defaultdict(list)  # year -> [(female_successes, talks)]
    for s in scholars:
        g = s.get("gender")
        if g not in ("F", "M"):
            continue
        talks_by_year = Counter()
        for t in s.get("talks", []):
            y = t.get("year")
            if y:
                talks_by_year[y] += 1
        for y, k in talks_by_year.items():
            year_gender[y][g] += k
            year_clusters[y].append((k if g == "F" else 0, k))

    years_rows_html = ""
    for y in sorted(year_gender):
        w = year_gender[y]["F"]
        m = year_gender[y]["M"]
        t = w + m
        if not t:
            continue
        share = 100 * w / t
        lo, hi = cluster_robust_proportion_interval(year_clusters[y])
        bar_w = round(share, 1)
        years_rows_html += (
            f'<tr><td>{y}</td><td>{t}</td><td>{w}</td><td>{m}</td>'
            f'<td style="white-space:nowrap;">{share:.0f}% <span style="color:var(--muted); font-size:0.8rem;">[{100*lo:.0f}–{100*hi:.0f}]</span></td>'
            f'<td style="min-width:120px;"><div style="background:rgba(255,255,255,0.08); border-radius:4px; height:10px; position:relative;">'
            f'<div style="background:rgba(98,174,146,0.8); border-radius:4px; height:10px; width:{bar_w}%;"></div>'
            f'<div style="position:absolute; top:-2px; height:14px; border-left:1px solid rgba(255,255,255,0.45); left:{100*lo:.1f}%;"></div>'
            f'<div style="position:absolute; top:-2px; height:14px; border-left:1px solid rgba(255,255,255,0.45); left:{100*hi:.1f}%;"></div>'
            f'</div></td></tr>'
        )

    top_women = sorted(
        [s for s in scholars if s.get("gender") == "F" and int(s.get("total_talks") or 0) > 0],
        key=lambda s: -int(s.get("total_talks") or 0),
    )[:12]
    women_chips = "".join(
        f'<a class="chip" href="../s/{esc(s.get("url_slug",""))}.html">{esc(s.get("full_name_ru") or s.get("name",""))} ({s.get("total_talks",0)})</a>'
        for s in top_women
    )

    theme_labels = {
        "history_and_culture": "История, этнография",
        "religion_and_philosophy": "Религия, философия",
        "literature_and_poetry": "Литература, поэзия",
        "linguistics_and_philology": "Лингвистика, филология",
        "art_and_material_culture": "Искусство и мат. культура",
    }
    l1_gender = defaultdict(lambda: {"F": 0, "M": 0})
    for s in scholars:
        g = s.get("gender")
        if g not in ("F", "M"):
            continue
        l1_gender[s.get("dominant_theme") or "unspecified"][g] += 1

    l1_rows = "".join(
        f'<tr><td>{esc(theme_labels.get(code, code))}</td><td>{v["F"]+v["M"]}</td><td>{v["F"]}</td><td>{v["M"]}</td><td>{round(100*v["F"]/(v["F"]+v["M"]),1)}%</td></tr>'
        for code, v in sorted(l1_gender.items(), key=lambda kv: -sum(kv[1].values()))
        if code in theme_labels and v["F"] + v["M"] > 0
    )

    ratio_str = f"1:{men_all/women_all:.1f}" if women_all else "&#8212;"

    body = f'''<header>
<h1>Гендерный баланс</h1>
<p>Анализ гендерного состава участников Зографских и Рериховских чтений (2004&ndash;2026) по данным опубликованных программ.</p>
</header>
<section class="grid">
<article class="card"><strong>Женщин</strong><div class="metric">{women_all}</div></article>
<article class="card"><strong>Мужчин</strong><div class="metric">{men_all}</div></article>
<article class="card"><strong>Соотношение Ж:М</strong><div class="metric">{ratio_str}</div><div class="meta">{round(100*women_all/known)}% женщин из {known} с известным полом</div></article>
<article class="card"><strong>Докладов на учёного</strong><div class="metric">{round(sum(int(s.get("total_talks") or 0) for s in scholars if s.get("gender")=="F")/women_all,1) if women_all else 0} / {round(sum(int(s.get("total_talks") or 0) for s in scholars if s.get("gender")=="M")/men_all,1) if men_all else 0}</div><div class="meta">Ж / М среднее</div></article>
</section>
<h2>Доля женщин среди докладчиков по годам</h2>
<p style="color:var(--muted);font-size:0.85rem;">Единица счёта — авторские участия в данном году. В скобках — 95%-ный <strong>кластер-робастный</strong> интервал (кластер = учёный внутри года): повторные доклады одного человека не считаются независимыми, поэтому полосы шире, чем у i.i.d. интервала Уилсона. Колебания между соседними годами внутри пересекающихся интервалов не следует интерпретировать как тренд.</p>
<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead><tr><th style="text-align:left">Год</th><th>Участий</th><th>Ж</th><th>М</th><th>% Ж [95% ДИ]</th><th></th></tr></thead>
<tbody>{years_rows_html}</tbody>
</table></div>
<h2>Распределение по дисциплинам</h2>
<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead><tr><th style="text-align:left">Дисциплина</th><th>Всего</th><th>Ж</th><th>М</th><th>% Ж</th></tr></thead>
<tbody>{l1_rows}</tbody>
</table></div>
<h2>Топ женщин-исследователей</h2>
<div class="chip-row">{women_chips}</div>
<p style="margin-top:1.5rem;color:var(--muted);">Всего учёных: {len(scholars)}; пол определён для {known} (Ж: {women_all}, М: {men_all}), не определён для {unknown_all}. Данные основаны на конференционных программах и могут не отражать полный гендерный баланс дисциплины.</p>
<h2>Методика</h2>
<p style="color:var(--muted);">Пол выводится автоматически из русскоязычного имени (однозначное личное имя, затем отчество, затем склонение фамилии; функция <code>classify_gender</code> в <code>publication_helpers.py</code>). Это вероятностная атрибуция, а не самоидентификация. Имена, не позволяющие надёжного вывода, учитываются отдельной категорией «не определён» и не исключаются из знаменателей. Протокол ручной валидации и измеренная доля ошибок: <code>tools/validate_gender_inference.py</code>; порядок исправления и возражений &mdash; в <a href="https://github.com/gasyoun/IndologyScholars/blob/main/docs/persons-data-policy.md">политике персональных данных</a>.</p>
<p style="color:var(--muted);">Интервалы доли женщин по годам: <code>cluster_robust_proportion_interval</code> (sandwich SE по кластерам-учёным, поправка G/(G−1); при одном кластере — fallback на Wilson). Точечная оценка остаётся долей участий; меняется только ширина ДИ, чтобы не завышать точность при повторных выступлениях одного докладчика.</p>'''

    write_text(
        "findings/gender.html",
        page_shell(
            f"Гендерный баланс | {SITE_NAME}",
            f"Гендерный анализ: {women_all} женщин, {men_all} мужчин, соотношение {ratio_str}.",
            "findings/gender.html",
            body,
            [page_data("Гендерный баланс", "Анализ гендерного состава участников индологических конференций.", "findings/gender.html", page_type="Article"),
             make_breadcrumbs([("Главная", ""), ("Гендерный баланс", "findings/gender.html")])],
        ),
    )


def generate_theme_evolution_page():
    """H1516: theme/meso code share by year from meso_codes_deepseek.csv."""
    rows = load_csv_rows("analytics_output/meso_codes_deepseek.csv")
    year_code = defaultdict(Counter)
    year_total = Counter()
    for row in rows:
        try:
            year = int(row.get("year") or 0)
        except (TypeError, ValueError):
            continue
        if year < 2000:
            continue
        codes = [c.strip() for c in (row.get("meso_codes") or "").split("|") if c.strip()]
        if not codes:
            codes = ["_unclassified"]
        # One presentation contributes once per year; multi-label codes each get 1.
        year_total[year] += 1
        for code in codes:
            if code == "bengal_bhakti_modernity":
                year_code[year]["bengal"] += 1
                year_code[year]["bhakti_vaishnava"] += 1
            else:
                year_code[year][code] += 1

    # Top codes overall (exclude unclassified for the chart keys).
    overall = Counter()
    for y, ctr in year_code.items():
        overall.update(ctr)
    top_codes = [c for c, _ in overall.most_common(12) if c != "_unclassified"][:8]

    # Write analytics CSV (derive-don't-store companion).
    out_rows = []
    for year in sorted(year_total):
        denom = year_total[year] or 1
        for code in top_codes:
            cnt = year_code[year].get(code, 0)
            out_rows.append({
                "year": year,
                "meso_code": code,
                "label": MESO_LABELS.get(code, code),
                "count": cnt,
                "presentations": year_total[year],
                "share": round(cnt / denom, 4),
            })
        uncl = year_code[year].get("_unclassified", 0)
        out_rows.append({
            "year": year,
            "meso_code": "_unclassified",
            "label": "без meso-кода",
            "count": uncl,
            "presentations": year_total[year],
            "share": round(uncl / denom, 4),
        })
    Path("analytics_output").mkdir(exist_ok=True)
    with open("analytics_output/theme_share_by_year.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["year", "meso_code", "label", "count", "presentations", "share"],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(out_rows)

    # Simple HTML: table of shares + stacked bar approximation.
    palette = [
        "#62ae92", "#6c5ce7", "#e17055", "#0984e3", "#fdcb6e",
        "#00b894", "#a29bfe", "#d63031", "#636e72",
    ]
    code_color = {c: palette[i % len(palette)] for i, c in enumerate(top_codes)}
    legend = "".join(
        f'<span class="chip" style="border-color:{code_color[c]};">'
        f'<span style="display:inline-block;width:10px;height:10px;border-radius:2px;'
        f'background:{code_color[c]};margin-right:0.35rem;"></span>'
        f'{esc(MESO_LABELS.get(c, c))}</span>'
        for c in top_codes
    )
    bar_rows = ""
    for year in sorted(year_total):
        denom = year_total[year] or 1
        segments = ""
        for c in top_codes:
            share = 100 * year_code[year].get(c, 0) / denom
            if share <= 0:
                continue
            segments += (
                f'<div title="{esc(MESO_LABELS.get(c, c))}: {share:.1f}%" '
                f'style="display:inline-block;height:18px;width:{share:.2f}%;'
                f'background:{code_color[c]};"></div>'
            )
        other = 100 - sum(100 * year_code[year].get(c, 0) / denom for c in top_codes)
        if other > 0.5:
            segments += (
                f'<div title="прочее / без кода: {other:.1f}%" '
                f'style="display:inline-block;height:18px;width:{other:.2f}%;'
                f'background:rgba(255,255,255,0.12);"></div>'
            )
        bar_rows += (
            f'<tr><td>{year}</td><td>{year_total[year]}</td>'
            f'<td style="min-width:280px;"><div style="white-space:nowrap;background:rgba(255,255,255,0.04);'
            f'border-radius:4px;overflow:hidden;line-height:0;">{segments}</div></td></tr>'
        )

    # Compact numeric table: year × top codes share %.
    head_cells = "".join(f"<th>{esc(MESO_LABELS.get(c, c))}</th>" for c in top_codes)
    num_rows = ""
    for year in sorted(year_total):
        denom = year_total[year] or 1
        cells = "".join(
            f"<td>{100 * year_code[year].get(c, 0) / denom:.0f}%</td>" for c in top_codes
        )
        num_rows += f"<tr><td>{year}</td><td>{year_total[year]}</td>{cells}</tr>"

    body = f'''<header>
<h1>Эволюция тем (meso-коды)</h1>
<p>Доля докладов с выбранными meso-кодами по годам (2004–2026). Источник:
<code>analytics_output/meso_codes_deepseek.csv</code>. Один доклад может нести несколько кодов;
доля кода = число докладов с этим кодом / число докладов года (сумма долей может превышать 100%).</p>
</header>
<section class="grid">
<article class="card"><strong>Годов</strong><div class="metric">{len(year_total)}</div></article>
<article class="card"><strong>Докладов с кодами</strong><div class="metric">{sum(year_total.values())}</div></article>
<article class="card"><strong>Уникальных meso</strong><div class="metric">{len(overall)}</div></article>
</section>
<h2>Топ meso-кодов по годам (stacked share)</h2>
<div class="chip-row" style="margin-bottom:1rem;">{legend}</div>
<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:0.9rem;">
<thead><tr><th style="text-align:left">Год</th><th>Докладов</th><th>Доли</th></tr></thead>
<tbody>{bar_rows}</tbody>
</table></div>
<h2>Таблица долей (%)</h2>
<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:0.85rem;">
<thead><tr><th style="text-align:left">Год</th><th>n</th>{head_cells}</tr></thead>
<tbody>{num_rows}</tbody>
</table></div>
<p class="meta" style="margin-top:1.5rem;">CSV: <a href="../analytics_output/theme_share_by_year.csv">theme_share_by_year.csv</a>.
Классификация meso — DeepSeek + overrides; не ранжирование «важности» тем.</p>'''

    write_text(
        "findings/theme-evolution.html",
        page_shell(
            f"Эволюция тем | {SITE_NAME}",
            "Time-series of meso theme codes across conference editions (2004–2026).",
            "findings/theme-evolution.html",
            body,
            [
                page_data(
                    "Эволюция тем",
                    "Доля meso-кодов по годам конференций.",
                    "findings/theme-evolution.html",
                    page_type="Article",
                ),
                make_breadcrumbs([("Главная", ""), ("Эволюция тем", "findings/theme-evolution.html")]),
            ],
        ),
    )


def generate_mobility_page():
    """Phase-2 geographic mobility page (H2416): recomputable metrics + gravity tables."""
    summary = {}
    summary_path = Path("analytics_output/geographic_mobility_summary.json")
    if summary_path.exists():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            summary = {}

    mover_rows = load_csv_rows("analytics_output/geographic_mobility_movers.csv")
    dist_rows = load_csv_rows("analytics_output/geographic_mobility_distribution.csv")
    if not dist_rows:
        dist_rows = load_csv_rows("article/hypothesis_output/geographic_presentation_distribution.csv")
    ret_rows = load_csv_rows("analytics_output/geographic_mobility_retention.csv")
    if not ret_rows:
        ret_rows = load_csv_rows("article/hypothesis_output/geographic_speaker_retention.csv")

    # Fall back to live site_data if mobility CSVs not yet generated
    scholars = load_site_data().get("scholars", [])
    if not mover_rows:
        city_list = []
        for s in scholars:
            cities = set()
            for t in s.get("talks", []):
                g = t.get("geography", {})
                c = g.get("ru", "") if isinstance(g, dict) else ""
                if c and c not in ("Не указана", ""):
                    cities.add(c)
            if len(cities) > 1:
                city_list.append((s.get("full_name_ru") or s.get("name", ""), sorted(cities), s.get("url_slug", "")))
        city_list.sort(key=lambda x: -len(x[1]))
        aff_changes = sum(1 for s in scholars if s.get("has_changed_affiliations"))
        total = len(scholars)
        avg_cities = round(sum(len(c[1]) for c in city_list) / len(city_list), 1) if city_list else 0
        mobility_pct = round(100 * len(city_list) / total, 1) if total else 0
        aff_change_pct = round(100 * aff_changes / total, 1) if total else 0
        n_movers = len(city_list)
        rows = "".join(
            f'<tr><td><a href="../s/{esc(slug)}.html">{esc(name)}</a></td><td>{esc(", ".join(cities))}</td></tr>'
            for name, cities, slug in city_list[:40]
        )
    else:
        total = int(summary.get("n_scholars") or len(scholars) or 0)
        n_movers = int(summary.get("multi_city_movers") or len(mover_rows))
        aff_changes = int(summary.get("affiliation_changers") or 0)
        if not aff_changes:
            aff_changes = sum(1 for s in scholars if s.get("has_changed_affiliations"))
        avg_cities = summary.get("avg_cities_among_movers") or 0
        mobility_pct = summary.get("multi_city_pct")
        if mobility_pct is None:
            mobility_pct = round(100 * n_movers / total, 1) if total else 0
        aff_change_pct = summary.get("affiliation_changer_pct")
        if aff_change_pct is None:
            aff_change_pct = round(100 * aff_changes / total, 1) if total else 0
        rows = "".join(
            (
                f'<tr><td><a href="../s/{esc(r.get("url_slug") or r.get("person_id"))}.html">'
                f'{esc(r.get("display_name"))}</a></td>'
                f'<td>{esc((r.get("cities") or "").replace("; ", ", "))}</td></tr>'
            )
            for r in mover_rows[:40]
            if r.get("url_slug") or r.get("person_id")
        )

    def data_table(headers, body_cells):
        th = "".join(f"<th>{esc(h)}</th>" for h in headers)
        trs = []
        for cells in body_cells:
            trs.append("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in cells) + "</tr>")
        return (
            f'<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;">'
            f'<thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'
        )

    dist_html = ""
    if dist_rows:
        dist_html = (
            "<h2>Географическая гравитация площадок</h2>"
            "<p>Доли докладов по городу аффилиации (SPb / Москва / регионы и зарубежье), "
            "отдельно для Зографских и Рериховских чтений. Бакеты выводятся из текста аффилиации "
            "в программе (те же правила, что в paper hypothesis H9).</p>"
            + data_table(
                ["Город", "Зограф докладов", "Зограф %", "Рерих докладов", "Рерих %"],
                [
                    [
                        r.get("city"),
                        r.get("zograf_talks"),
                        r.get("zograf_pct"),
                        r.get("roerich_talks"),
                        r.get("roerich_pct"),
                    ]
                    for r in dist_rows
                ],
            )
        )

    ret_html = ""
    if ret_rows:
        ret_html = (
            "<h2>Удержание по домашнему городу</h2>"
            "<p>Доля участников с докладами в ≥2 разных годах внутри своего city-bucket. "
            "Регионы/зарубежье удерживаются слабее столиц — это corpus-level retention, "
            "не доказательство «прекаризации».</p>"
            + data_table(
                ["Город", "Спикеров", "Возвращавшихся", "Retention %"],
                [
                    [
                        r.get("city"),
                        r.get("total_speakers"),
                        r.get("returning_speakers"),
                        r.get("retention_pct"),
                    ]
                    for r in ret_rows
                ],
            )
        )

    body = f'''<header>
<h1>Межинституциональная мобильность</h1>
<p>Анализ переходов учёных между городами и институциями за период 2004–2026 по данным опубликованных программ.</p>
</header>
<section class="grid">
<article class="card"><strong>Учёных с переездами</strong><div class="metric">{n_movers}</div><div class="meta">из {total} ({mobility_pct}%)</div></article>
<article class="card"><strong>Меняли аффилиацию</strong><div class="metric">{aff_changes}</div><div class="meta">из {total} ({aff_change_pct}%)</div></article>
<article class="card"><strong>Среднее городов</strong><div class="metric">{avg_cities}</div><div class="meta">среди multi-city</div></article>
</section>
<div class="note" style="border-left:3px solid var(--accent);background:var(--panel);padding:1rem 1.25rem;margin:1.5rem 0;color:var(--muted);">
Город в программе ≠ место работы. City-only аффилиация часто формат Зографа, а не биографический «отрыв от института» (см. paper H4).
Регенерация: <code>python tools/compute_geographic_mobility.py</code> → затем пересборка страницы.
</div>
{dist_html}
{ret_html}
<h2>Учёные, выступавшие из нескольких городов</h2>
<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;">
<thead><tr><th>Учёный</th><th>Города</th></tr></thead>
<tbody>{rows}</tbody>
</table></div>
<p style="color:var(--muted);margin-top:1.5rem;">Источник: <code>analytics_output/geographic_mobility_*.csv</code> + <code>geographic_mobility_summary.json</code> (H2416). Города извлекаются из текста аффилиации в программах через <code>geography.json</code>.</p>'''

    write_text(
        "findings/mobility.html",
        page_shell(
            "Мобильность | " + SITE_NAME,
            f"Анализ мобильности: {n_movers} учёных с переездами, {aff_changes} меняли аффилиацию.",
            "findings/mobility.html",
            body,
            [page_data("Мобильность", "Анализ переходов учёных между городами и институциями.", "findings/mobility.html", page_type="Article"),
             make_breadcrumbs([("Главная", ""), ("Мобильность", "findings/mobility.html")])],
        ),
    )


def generate_voting_page(records):
    records_by_id = presentation_records_by_id(records)
    talks = []
    for talk in records_by_id.values():
        pid = clean_text(talk.get("presentation_id") or "")
        if not pid:
            continue
        title = clean_text(talk.get("title") or "Доклад")
        session_title = clean_text(talk.get("session_title") or talk.get("session") or "")
        if not session_title or session_title.strip(" .").lower() == "перерыв":
            session_title = "Секция не указана"
        talks.append(
            {
                "id": pid,
                "title": title,
                "speaker": clean_text(talk.get("speaker") or talk.get("author") or ""),
                "year": int(talk.get("year") or 0),
                "series": series_label(talk.get("series_key") or talk.get("series"), "ru"),
                "date": clean_text(talk.get("date") or ""),
                "time": normalize_time_interval(talk.get("time_interval"), ""),
                "session": session_title,
                "order": int(talk.get("order_in_session") or 0),
                "path": presentation_path(pid, title),
            }
        )
    talks.sort(key=lambda item: (-item["year"], item["date"], item["series"], item["session"], item["order"], item["title"]))
    years = sorted({talk["year"] for talk in talks if talk["year"]}, reverse=True)
    default_year = years[0] if years else BUILD_DATE[:4]
    payload = json.dumps(talks, ensure_ascii=False).replace("</", "<\\/")
    body = _JINJA_ENV.get_template(
        'voting_body.html'
    ).render(
        v000=(str(esc(default_year))),
        v001=(str(payload)),
        v002=(str(json.dumps(default_year))),
        v003=(str(json.dumps(default_year))),
        v004=(str(json.dumps(VOTE_TEACHER_FORM_URL)))
    )
    write_text(
        "voting.html",
        page_shell(
            f"Отметки слушателя по докладам | {SITE_NAME}",
            "Локальная страница для отметок слушателя: какие доклады слушали и какие понравились.",
            "voting.html",
            body,
            [page_data("Отметки слушателя по докладам", "Локальные отметки слушателя по докладам.", "voting.html"), make_breadcrumbs([("Главная", ""), ("Отметки слушателя", "voting.html")])],
        ),
    )


def generate_known_relationships_page(data):
    rows = load_csv_rows("curation/known_relationships.csv")
    scholars_by_id = {scholar.get("id"): scholar for scholar in data.get("scholars", [])}

    def person_link(person_id, fallback):
        scholar = scholars_by_id.get(person_id)
        name = scholar.get("full_name_ru") if scholar else fallback
        if scholar and scholar.get("url_slug"):
            return f'<a href="s/{esc(scholar["url_slug"])}.html">{esc(name)}</a>'
        return esc(name)

    relation_rows = []
    for row in rows:
        source = person_link(row.get("source_person_id"), row.get("source_name"))
        target = person_link(row.get("target_person_id"), row.get("target_name"))
        relation_rows.append(
            "<tr>"
            f"<td>{source}</td>"
            f"<td>{esc(row.get('relation_label_ru') or row.get('relation_type'))}</td>"
            f"<td>{target}</td>"
            f"<td>{esc(row.get('temporal') or '')}</td>"
            "</tr>"
        )

    body = _JINJA_ENV.get_template(
        'known_relationships_body.html'
    ).render(
        v000=(str(''.join(relation_rows)))
    )
    write_text(
        "known-relationships.html",
        page_shell(
            f"Известные внесетевые связи | {SITE_NAME}",
            "Кураторская таблица известных отношений между участниками индологического поля, которые не всегда видны в сетевых источниках.",
            "known-relationships.html",
            body,
            [
                page_data("Известные внесетевые связи", "Проверяемый слой отношений, не выводимых из конференционной сети.", "known-relationships.html"),
                make_breadcrumbs([("Главная", ""), ("Известные внесетевые связи", "known-relationships.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )


def generate_registry_page(data):
    """Registry of Russian-language indologists who have NOT presented at the
    Zograf/Roerich Readings. Curated source: curation/non_participant_indologists.csv.
    Kept separate from the conference catalogue so it never enters conference
    statistics (see docs/roster-merge-design.md)."""
    rows = load_csv_rows("curation/non_participant_indologists.csv")
    # H484: figures migrated into the historical prosopography spine now have their own
    # memorial pages, so they must NOT also appear here (migrated, not duplicated). Drop
    # any row whose registry_id was claimed by curation/historical_persons.csv.
    migrated = {
        (r.get("registry_id") or "").strip()
        for r in load_csv_rows("curation/historical_persons.csv")
        if (r.get("registry_id") or "").strip()
    }
    rows = [r for r in rows if (r.get("registry_id") or "").strip() not in migrated]
    # Stable display order: by Russian full name.
    rows.sort(key=lambda r: (r.get("full_name_ru") or "").lower())

    def life_years(row):
        b = (row.get("birth_year") or "").strip()
        d = (row.get("death_year") or "").strip()
        if b and d:
            return f"{b}–{d}"
        if b:
            return f"род. {b}"
        if d:
            return f"–{d}"
        return "?"

    def name_cell(row):
        name = row.get("full_name_ru") or row.get("full_name_en") or row.get("registry_id")
        src = (row.get("source_url") or "").strip()
        marker = ""
        if (row.get("status") or "").strip() != "verified":
            marker = ' <span class="needs-source" title="Требуется источник">(?)</span>'
        if src:
            return f'<a href="{esc(src)}" rel="nofollow noopener" target="_blank">{esc(name)}</a>{marker}'
        return f"{esc(name)}{marker}"

    verified = sum(1 for r in rows if (r.get("status") or "").strip() == "verified")
    table_rows = []
    for row in rows:
        table_rows.append(
            # id = the stable RIND_ registry_id, so a PD-page (or any external) record can
            # deep-link one row instead of the whole table (H6971).
            f'<tr id="{esc((row.get("registry_id") or "").strip())}">'
            f"<td>{name_cell(row)}</td>"
            f"<td>{esc(life_years(row))}</td>"
            f"<td>{esc(row.get('field') or '')}</td>"
            f"<td>{esc(row.get('role') or '')}</td>"
            f"<td>{esc(row.get('affiliation') or '')}</td>"
            "</tr>"
        )

    body = _JINJA_ENV.get_template(
        'registry_body.html'
    ).render(
        v000=(str(esc(str(data.get('summary', {}).get('total_scholars', ''))))),
        v001=(str(esc(str(data.get('summary', {}).get('unique_presentations', ''))))),
        v002=(str(len(rows))),
        v003=(str(verified)),
        v004=(str(len(rows) - verified)),
        v005=(str(''.join(table_rows)))
    )
    write_text(
        "indologists.html",
        page_shell(
            f"Индологи вне программы чтений | {SITE_NAME}",
            "Реестр индологов, не выступавших на Зографских и Рериховских чтениях; отдельный от каталога докладчиков слой.",
            "indologists.html",
            body,
            [
                page_data("Индологи вне программы чтений", "Реестр индологов, не входящих в конференционный корпус.", "indologists.html"),
                make_breadcrumbs([("Главная", ""), ("Индологи вне программы чтений", "indologists.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )


def generate_download_page(data):
    summary = data.get("summary", {})
    resources = [
        ("SQLite database", "conferences.db", "Normalized relational source of events, sessions, presentations, people, venues, and affiliation strings."),
        ("Dashboard payload", "site_data.json", "Generated browser data used by the interactive dashboard and static scholar pages."),
        ("RDF/Turtle knowledge graph", "indology_knowledge_graph.ttl", "Linked Open Data graph (schema.org + FOAF + OWL) with scholar profiles, presentations, affiliations, and Wikidata/ORCID/VIAF sameAs links."),
        ("Static search index", "search-index.json", "Compact JSON index for generated scholar and presentation pages."),
        ("Citation metadata", "CITATION.cff", "Machine-readable citation record for dataset/software reuse."),
        ("Frictionless datapackage", "datapackage.json", "Dataset metadata, resource list, license, and source notes."),
        ("Data dictionary", "data_dictionary.md", "Human-readable field guide for reusable CSV, JSON, SQLite, and generated publication outputs."),
        ("Example analysis notebook", "notebooks/example_analysis.py", "Python script demonstrating loading, descriptive statistics, gender trends, theme distribution, and null-model overlap test."),
        ("Geography & Wikidata mappings", "assets/data/geography.json", "City name aliases, coordinates, and Wikidata Q-ID mappings for cities and L1 themes."),
        ("Wikidata QuickStatements batch", "analytics_output/wikidata_batch.txt", "Pre-formatted batch for creating top-20 scholar Wikidata items via QuickStatements v2."),
        ("Data quality report", "analytics_output/data_quality_report.json", "Machine-readable quality checks and review samples."),
        ("Keyword statistics", "analytics_output/keyword_stats.csv", "Per-keyword presentation counts and example titles."),
        ("Keyword filter audit", "analytics_output/keyword_filter_audit.csv", "Public/hidden keyword decisions with reasons and example titles."),
        ("Biographical provenance", "analytics_output/field_provenance_biographical.csv", "Field-level provenance for curated person names and life dates."),
        ("Authority provenance", "analytics_output/field_provenance_authority.csv", "Field-level provenance for external identifiers and organization authority records."),
        ("Theme provenance", "analytics_output/field_provenance_themes.csv", "Field-level provenance for generated presentation theme labels."),
        ("Renou presentations", "analytics_output/renou_presentations.csv", "Presentation-level Renou state/register matches from conference titles and tags."),
        ("Renou matches", "analytics_output/renou_presentation_matches.csv", "Sparse Renou rule hits with matched terms, rule IDs, confidence labels, and presentation links."),
        ("Renou state summary", "analytics_output/renou_state_summary.csv", "Main-site conference presentation counts by Renou I-V state axis."),
        ("Renou register summary", "analytics_output/renou_register_summary.csv", "Main-site conference presentation counts by Renou register lattice."),
        ("Renou cross-site state comparison", "analytics_output/renou_cross_site_state_comparison.csv", "Conference presentations compared with INDOLOGY archive messages and threads by Renou state code."),
        ("Renou cross-site register comparison", "analytics_output/renou_cross_site_register_comparison.csv", "Conference presentations compared with INDOLOGY archive messages and threads by Renou register code."),
        ("Renou export index", "analytics_output/renou_export_index.csv", "Filtered Renou CSV exports for each matched state/register."),
        ("Argument scale", "analytics_output/gumilyov_scale.csv", "Presentation-level argument-scale levels (canonical column argument_level; gumilyov_level kept as a legacy alias)."),
        ("Expert classification decisions", "analytics_output/classification_overrides.csv", "Reviewed revisions to themes, meso-levels, and argument-scale levels, with a rationale for each affected presentation."),
        ("Human review index", "analytics_output/human_review_index.csv", "Unified curator-facing inbox for open manual review items across authority IDs, identity, classification, spacetime, affiliation, lineage, and data-quality queues."),
        ("Scientometrics guardrails", "analytics_output/scientometrics_guardrails.csv", "Index of eight responsible-metrics guardrails and their generated review artifacts."),
        ("Scientometrics claim registry", "analytics_output/scientometrics_claim_registry.csv", "Allowed claim families, required evidence, and forbidden overclaims for public interpretation."),
        ("Coverage bias audit", "analytics_output/coverage_bias_audit.csv", "Per-source authority/index coverage audit for responsible use of ORCID, Wikidata, VIAF, OpenAlex, Wikipedia, RINC, and related signals."),
        ("FAIR reuse audit", "analytics_output/fair_reuse_maturity_audit.csv", "Findability, accessibility, interoperability, and reusability checklist for release review."),
        ("Coauthorship review", "analytics_output/coauthorship_review.csv", "Source-backed review queue for multi-person presentation lines before treating them as coauthorship."),
        ("Senior absence audit", "analytics_output/senior_absence_audit.csv", "Review queue for frequent senior-generation participants absent after 2022 or from the 2026 programme."),
        ("Senior biographical verification", "curation/senior_biographical_verification.csv", "Curated external sources used to check whether senior-generation absence rows can be explained biographically."),
        ("Known relationships", "curation/known_relationships.csv", "Curated review table for relationships not always visible from conference-network sources."),
        ("Eastern Faculty alumni candidates", "curation/eastern_faculty_alumni.csv", "Curated candidate filter for SPbU Oriental Faculty alumni; rows need source-backed confirmation before strong claims."),
        ("Presentation-person exclusions", "curation/presentation_person_exclusions.csv", "Curated removals of machine-parsed presentation-person links after human review."),
        ("Verified affiliation spans", "curation/verified_affiliation_spans.csv", "Dated, source-backed institutional trajectories; tentative open continuations into later gaps are marked (?)."),
        ("YouTube video list", "analytics_output/youtube_video_list.csv", "Source inventory of collected recordings; public discovery is attached to presentation records."),
        ("YouTube mapping", "analytics_output/video_presentation_mapping.csv", "Video-to-presentation matching status used to display recording availability on presentations."),
        ("Network nodes", "analytics_output/network_nodes.csv", "Typed person, event, organization, and theme nodes for downstream network analysis."),
        ("Network edges", "analytics_output/network_edges.csv", "Weighted edges with explicit relation types for participation, affiliation, theme, and co-presence analysis."),
        ("Publication file manifest", "analytics_output/publication_file_manifest.csv", "Generated file list with byte sizes and SHA-256 checksums for reproducible release checks."),
        ("Analytics exports", "analytics_output/", "CSV exports and derived analytical report material."),
    ]
    cards = []
    distributions = []
    for title, path, description in resources:
        cards.append(
            f"""
            <article class="card">
                <strong><a href="{esc(path)}">{esc(title)}</a></strong>
                <div class="meta">{esc(description)}</div>
                <div class="meta">{esc(file_size_label(path))}</div>
            </article>
            """
        )
        distributions.append(
            {
                "@type": "DataDownload",
                "name": title,
                "contentUrl": site_url(path),
                "description": description,
            }
        )

    body = f"""
        <header>
            <h1>Download data</h1>
            <p>Reusable dataset outputs for citation, audit, and downstream digital humanities work.</p>
        </header>
        <section class="grid">
            <article class="card"><strong>Scholars</strong><div class="meta">{esc(summary.get("total_scholars", 0))}</div></article>
            <article class="card"><strong>Presentation records</strong><div class="meta">{esc(summary.get("total_presentations", 0))}</div></article>
            <article class="card"><strong>Events</strong><div class="meta">{esc(summary.get("total_events", 0))}</div></article>
        </section>
        <article class="card" style="margin-bottom:1.5rem; border-color:rgba(98,174,146,0.3); background:rgba(98,174,146,0.05);">
            <strong>Dataset DOI</strong>
            <div class="meta" style="margin-top:0.3rem;">
                <a href="https://doi.org/10.5281/zenodo.21360652"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.21360652.svg" alt="DOI" style="height:20px;"></a>
                <br>
                Cite as: Gasūns, M. (2026). <em>IndologyScholars: Archive of Talks in Russian Indology</em> [Data set]. Zenodo. https://doi.org/10.5281/zenodo.21360652
                <br>
                <span style="color:var(--muted);">Concept DOI from Zenodo-GitHub (all versions). Pin version DOI <code>10.5281/zenodo.21847873</code> for v1.6.7.</span>
            </div>
        </article>
        <h2>Files</h2>
        <section class="grid">{''.join(cards)}</section>

        <h2 style="margin-top:2.5rem;">Reproducibility</h2>
        <div class="card" style="padding: 2rem;">
            <p>The entire dataset is generated deterministically from primary source HTML caches. To reproduce the current build locally:</p>
            <ol>
                <li><code>python build_and_populate_db.py</code> (Creates the SQLite database and generates deterministic <code>presentation_id</code> hashes based on event, year, title, speaker, and session order)</li>
                <li><code>python generate_analytics.py</code> (Generates all CSV exports and networks)</li>
                <li><code>python generate_site_data.py</code> (Compiles the browser payload)</li>
                <li><code>python generate_scholars_pages.py</code> (Builds individual static profiles)</li>
                <li><code>python generate_publication_pages.py</code> (Builds all other pages, search index, and updates index.html)</li>
                <li><code>python validate_publication.py</code> (Runs integrity checks)</li>
            </ol>
            <p><strong>Pipeline Version:</strong> {esc(PIPELINE_VERSION)}</p>
            <p><strong>Build Date:</strong> {esc(BUILD_DATE)}</p>
        </div>
    """
    structured = [
        page_data("Download data", "Reusable dataset files for the archive.", "download-data.html"),
        {
            "@context": "https://schema.org",
            "@type": "Dataset",
            "name": SITE_NAME,
            "url": SITE_URL,
            "license": "https://www.apache.org/licenses/LICENSE-2.0",
            "creator": {"@type": "Person", "name": AUTHOR_NAME},
            "temporalCoverage": f"{summary.get('start_year', 2004)}/{summary.get('end_year', 2025)}",
            "distribution": distributions,
        },
        make_breadcrumbs([("Home", ""), ("Download data", "download-data.html")]),
    ]
    write_text(
        "download-data.html",
        page_shell(
            f"Download data | {SITE_NAME}",
            "Download SQLite, dashboard data, search index, citation metadata, analytics CSVs, and quality reports.",
            "download-data.html",
            body,
            structured,
        ),
    )


def collect_data_quality(data):
    report = {
        "schema_version": DATA_SCHEMA_VERSION,
        "generated": BUILD_DATE,
        "build": {
            "source": "IndologyScholars",
            "pipeline_version": PIPELINE_VERSION,
            "generator": "generate_publication_pages.py",
        },
        "summary": data.get("summary", {}),
        "checks": [],
        "samples": {},
    }
    if not Path(DB_PATH).exists():
        report["checks"].append({"id": "database", "label": "SQLite database present", "severity": "error", "count": 1, "status": "missing"})
        return report

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    def add_check(check_id, label, severity, count, sample_rows=None, status=None):
        report["checks"].append(
            {
                "id": check_id,
                "label": label,
                "severity": severity,
                "count": count,
                "status": status or ("pass" if count == 0 else "review"),
            }
        )
        if sample_rows:
            report["samples"][check_id] = [dict(row) for row in sample_rows]

    dangling = cur.execute("""
        SELECT s.session_id, s.event_day_venue_id, s.session_title
        FROM session s
        LEFT JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
        WHERE edv.event_day_venue_id IS NULL
        ORDER BY s.session_id
        LIMIT 25
    """).fetchall()
    add_check("dangling_sessions", "Sessions without joinable event_day_venue", "error", len(dangling), dangling)

    missing_dates = cur.execute("""
        SELECT pr.presentation_id, p.display_name AS scholar, pr.title, e.year, es.series_name_en
        FROM presentation pr
        JOIN presentation_person pp ON pp.presentation_id = pr.presentation_id
        JOIN person p ON p.person_id = pp.person_id
        JOIN session s ON s.session_id = pr.session_id
        JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
        JOIN event_day ed ON ed.event_day_id = edv.event_day_id
        JOIN event e ON e.event_id = ed.event_id
        JOIN event_series es ON es.event_series_id = e.event_series_id
        WHERE ed.calendar_date IS NULL OR ed.calendar_date = ''
        ORDER BY e.year, pr.presentation_id
        LIMIT 25
    """).fetchall()
    total_missing_dates = cur.execute("""
        SELECT COUNT(*)
        FROM presentation pr
        JOIN session s ON s.session_id = pr.session_id
        JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
        JOIN event_day ed ON ed.event_day_id = edv.event_day_id
        WHERE ed.calendar_date IS NULL OR ed.calendar_date = ''
    """).fetchone()[0]
    add_check("missing_dates", "Presentations attached to undated event days", "warning", total_missing_dates, missing_dates)

    no_affiliation = cur.execute("""
        SELECT pp.presentation_id, p.display_name AS scholar, pr.title
        FROM presentation_person pp
        JOIN person p ON p.person_id = pp.person_id
        JOIN presentation pr ON pr.presentation_id = pp.presentation_id
        WHERE pp.affiliation_text_raw IS NULL OR TRIM(pp.affiliation_text_raw) = ''
        ORDER BY p.display_name
        LIMIT 25
    """).fetchall()
    total_no_affiliation = cur.execute("""
        SELECT COUNT(*) FROM presentation_person
        WHERE affiliation_text_raw IS NULL OR TRIM(affiliation_text_raw) = ''
    """).fetchone()[0]
    add_check("missing_affiliations", "Presentation-person rows without raw affiliation", "info", total_no_affiliation, no_affiliation)

    placeholder_titles = cur.execute("""
        SELECT pr.presentation_id, p.display_name AS scholar, pr.title
        FROM presentation pr
        JOIN presentation_person pp ON pp.presentation_id = pr.presentation_id
        JOIN person p ON p.person_id = pp.person_id
        WHERE LOWER(pr.title) LIKE '%уточняется%' OR LOWER(pr.title) LIKE '%tbd%' OR LOWER(pr.title) LIKE '%unspecified%'
        ORDER BY p.display_name
        LIMIT 25
    """).fetchall()
    total_placeholder_titles = cur.execute("""
        SELECT COUNT(*) FROM presentation
        WHERE LOWER(title) LIKE '%уточняется%' OR LOWER(title) LIKE '%tbd%' OR LOWER(title) LIKE '%unspecified%'
    """).fetchone()[0]
    add_check("placeholder_titles", "Presentations with placeholder-like titles", "info", total_placeholder_titles, placeholder_titles)

    duplicate_full_names = cur.execute("""
        SELECT full_name_ru, COUNT(*) AS people
        FROM person
        WHERE full_name_ru IS NOT NULL AND TRIM(full_name_ru) != ''
        GROUP BY full_name_ru
        HAVING COUNT(*) > 1
        ORDER BY people DESC, full_name_ru
        LIMIT 25
    """).fetchall()
    total_duplicate_full_names = cur.execute("""
        SELECT COUNT(*) FROM (
            SELECT full_name_ru
            FROM person
            WHERE full_name_ru IS NOT NULL AND TRIM(full_name_ru) != ''
            GROUP BY full_name_ru
            HAVING COUNT(*) > 1
        )
    """).fetchone()[0]
    add_check("duplicate_full_names", "Duplicate full Russian names after normalization", "warning", total_duplicate_full_names, duplicate_full_names)

    latin_initials = []
    for row in cur.execute("SELECT person_id, display_name, full_name_ru, normalized_key FROM person ORDER BY display_name").fetchall():
        name = row["display_name"] or ""
        if re.search(r"\b[A-Z]\.", name) and re.search(r"[А-Яа-яЁё]", name):
            latin_initials.append(dict(row))
    add_check("latin_initials", "Mixed Latin initials in Cyrillic names", "info", len(latin_initials), latin_initials[:25])

    conn.close()
    return report


# ---------------------------------------------------------------------------
# Phase 4 helper: split Cyrillic full name into (surname, first, patronymic)
# Handles:
#   'Цветкова Софья Олеговна'  -> ('Цветкова', 'Софья', 'Олеговна')
#   'С. О. Цветкова'           -> ('Цветкова', 'С', 'О')
#   'Александрова Н. В.'       -> ('Александрова', 'Н', 'В')
# ---------------------------------------------------------------------------
def extract_russian_name_parts(full_name_ru: str, display_name: str = "") -> tuple:
    """
    Return (surname, first_name_or_initial, patronymic_or_initial) from a Russian
    name string.  Falls back to display_name if full_name_ru is blank.
    All three parts may be empty strings but the tuple always has 3 elements.
    """
    name = (full_name_ru or display_name or "").strip()
    if not name:
        return ("", "", "")

    parts = name.split()
    if not parts:
        return ("", "", "")

    # Pattern: first part looks like initials "А." or "А. О."
    init_re = re.compile(r'^[А-ЯЁA-Z]\.$')

    if len(parts) == 1:
        return (parts[0], "", "")

    # Case: Initials + Surname  →  "А. О. Цветкова" or "А.О. Цветкова"
    if init_re.match(parts[0]):
        surname = parts[-1]
        initials = [p.rstrip(".") for p in parts[:-1] if p.strip(".")]
        first = initials[0] if len(initials) >= 1 else ""
        patron = initials[1] if len(initials) >= 2 else ""
        return (surname, first, patron)

    # Case: Surname + Initials  →  "Цветкова А. О." or "Цветкова А."
    if len(parts) >= 2 and init_re.match(parts[1]):
        surname = parts[0]
        initials = [p.rstrip(".") for p in parts[1:] if p.strip(".")]
        first = initials[0] if len(initials) >= 1 else ""
        patron = initials[1] if len(initials) >= 2 else ""
        return (surname, first, patron)

    # Case: Full Cyrillic  →  "Цветкова Софья Олеговна"
    if len(parts) >= 3:
        return (parts[0], parts[1], parts[2])
    if len(parts) == 2:
        return (parts[0], parts[1], "")

    return (parts[0], "", "")


def generate_authority_coverage(data, authority):
    scholars = data.get("scholars", [])
    persons_auth = authority.get("persons", {})

    coverage_rows = []
    review_queue = []

    total_scholars = len(scholars)
    scholars_with_any = 0
    total_orcid = 0
    total_wikidata = 0
    total_viaf = 0
    total_openalex = 0
    total_wikipedia = 0
    total_rinc = 0
    total_google_scholar = 0
    total_vk = 0
    total_official_url = 0

    for s in scholars:
        pid = s["id"]
        dname = s.get("display_name") or s.get("name") or ""
        fullname_ru = s.get("full_name_ru") or s.get("original_fullname") or ""

        person_auth = persons_auth.get(pid, {})
        pref_latin = person_auth.get("preferred_latin_name", "")

        urls_dict = clean_person_urls(person_auth)

        has_orcid = 1 if "orcid" in urls_dict else 0
        has_wikidata = 1 if "wikidata" in urls_dict else 0
        has_viaf = 1 if "viaf" in urls_dict else 0
        has_openalex = 1 if "openalex" in urls_dict else 0
        has_wikipedia = 1 if "wikipedia" in urls_dict else 0
        has_rinc = 1 if "rinc_author_id" in urls_dict else 0
        has_google = 1 if "google_scholar" in urls_dict else 0
        has_vk = 1 if "vk" in urls_dict else 0
        has_official = 1 if "official_url" in urls_dict else 0

        has_any = 1 if (has_orcid or has_wikidata or has_viaf or has_openalex or has_wikipedia or has_rinc or has_google or has_vk or has_official) else 0

        confidence = person_auth.get("confidence", "")
        checked_at = person_auth.get("checked_at", "")

        if has_any:
            scholars_with_any += 1
        total_orcid += has_orcid
        total_wikidata += has_wikidata
        total_viaf += has_viaf
        total_openalex += has_openalex
        total_wikipedia += has_wikipedia
        total_rinc += has_rinc
        total_google_scholar += has_google
        total_vk += has_vk
        total_official_url += has_official

        talks = s.get("total_talks", 0)

        coverage_rows.append({
            "person_id": pid,
            "display_name": dname,
            "full_name_ru": fullname_ru,
            "preferred_latin_name": pref_latin,
            "total_talks": talks,
            "has_orcid": has_orcid,
            "has_wikidata": has_wikidata,
            "has_viaf": has_viaf,
            "has_openalex": has_openalex,
            "has_wikipedia": has_wikipedia,
            "has_rinc": has_rinc,
            "has_google_scholar": has_google,
            "has_vk": has_vk,
            "has_official_url": has_official,
            "has_any_external_id": has_any,
            "authority_confidence": confidence,
            "checked_at": checked_at
        })

        reasons = []
        priority = 99

        if talks >= 5 and not has_any:
            reasons.append("Many talks and no external ID")
            priority = min(priority, 1)
        elif talks > 0 and not has_any:
            reasons.append("Active scholar and no external ID")
            priority = min(priority, 2)

        if re.search(r"\b[A-ZА-ЯЁ]\.", dname):
            reasons.append("Initials-only display name")
            priority = min(priority, 2)

        if not pref_latin:
            reasons.append("Missing preferred Latin name")
            priority = min(priority, 3)

        if has_any and (not confidence or not checked_at):
            reasons.append("Existing ID but missing confidence or checked_at")
            priority = min(priority, 4)

        if reasons:
            suggested_query = f"{fullname_ru or dname} индолог"
            # Phase 4: build precise eLIBRARY search URL from name parts
            surname, first_i, patron_i = extract_russian_name_parts(fullname_ru, dname)
            rinc_params = []
            if surname:
                rinc_params.append(f"fams={quote(surname)}")
            if first_i:
                rinc_params.append(f"imas={quote(first_i)}")
            if patron_i:
                rinc_params.append(f"otchs={quote(patron_i)}")
            rinc_search_url = (
                "https://elibrary.ru/authors.asp?" + "&".join(rinc_params)
                if rinc_params else ""
            )
            # Phase 4: build OpenAlex search URL from preferred Latin name
            openalex_search_url = (
                f"https://openalex.org/authors?search={quote(pref_latin)}"
                if pref_latin else ""
            )
            wikipedia_search_url = f"https://ru.wikipedia.org/w/index.php?search={quote(fullname_ru or dname)}"
            review_queue.append({
                "priority_rank": priority,
                "person_id": pid,
                "display_name": dname,
                "full_name_ru": fullname_ru,
                "total_talks": talks,
                "reason": "; ".join(reasons),
                "suggested_query": suggested_query,
                "rinc_search_url": rinc_search_url,
                "openalex_search_url": openalex_search_url,
                "wikipedia_search_url": wikipedia_search_url,
                "review_status": "todo"
            })

    review_queue.sort(key=lambda r: (r["priority_rank"], -r["total_talks"], r["display_name"]))

    Path("analytics_output").mkdir(exist_ok=True)

    with open("analytics_output/authority_coverage.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "person_id", "display_name", "full_name_ru", "preferred_latin_name", "total_talks",
            "has_orcid", "has_wikidata", "has_viaf", "has_openalex", "has_wikipedia", "has_rinc", "has_google_scholar",
            "has_vk", "has_official_url", "has_any_external_id", "authority_confidence", "checked_at"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for r in coverage_rows:
            writer.writerow(r)

    with open("analytics_output/authority_review_queue.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "priority_rank", "person_id", "display_name", "full_name_ru", "total_talks",
            "reason", "suggested_query", "rinc_search_url", "openalex_search_url",
            "wikipedia_search_url", "review_status"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for r in review_queue:
            writer.writerow(r)

    return {
        "total_scholars": total_scholars,
        "scholars_with_any": scholars_with_any,
        "total_orcid": total_orcid,
        "total_wikidata": total_wikidata,
        "total_viaf": total_viaf,
        "total_openalex": total_openalex,
        "total_wikipedia": total_wikipedia,
        "total_rinc": total_rinc,
        "total_google_scholar": total_google_scholar,
        "total_vk": total_vk,
        "total_official_url": total_official_url,
        "queue_size": len(review_queue)
    }


def generate_provenance_sidecars(data, authority, records):
    Path("analytics_output").mkdir(exist_ok=True)

    bio_rows = []
    if Path(DB_PATH).exists():
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        for row in conn.execute(
            """
            SELECT person_id, display_name, full_name_ru, full_name_en, birth_year, death_year, source_url
            FROM person
            ORDER BY display_name
            """
        ).fetchall():
            for field in ("full_name_ru", "full_name_en", "birth_year", "death_year"):
                value = row[field]
                if value is None or str(value).strip() == "":
                    continue
                confidence = "confirmed" if field in ("full_name_ru", "full_name_en") else "manual"
                bio_rows.append({
                    "entity_type": "person",
                    "entity_id": row["person_id"],
                    "display_name": row["display_name"],
                    "field_name": field,
                    "field_value": value,
                    "source_type": "curated_biographical_data",
                    "source_url": row["source_url"] or "",
                    "confidence": confidence,
                    "checked_at": BUILD_DATE,
                    "notes": "Loaded into person table during DB build.",
                })
        conn.close()

    with open("analytics_output/field_provenance_biographical.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "entity_type", "entity_id", "display_name", "field_name", "field_value",
            "source_type", "source_url", "confidence", "checked_at", "notes",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(bio_rows)

    authority_rows = []
    for person_id, person_auth in sorted((authority.get("persons") or {}).items()):
        if not isinstance(person_auth, dict):
            continue
        confidence = person_auth.get("confidence") or "unspecified"
        source = person_auth.get("source") or "authority_ids.json"
        checked_at = person_auth.get("checked_at") or ""
        for field_name, value in sorted(person_auth.items()):
            if field_name in {"confidence", "source", "checked_at", "notes"}:
                continue
            if value in (None, "", []):
                continue
            authority_rows.append({
                "entity_type": "person",
                "entity_id": person_id,
                "field_name": field_name,
                "field_value": json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value,
                "source_type": source,
                "confidence": confidence,
                "checked_at": checked_at,
                "notes": person_auth.get("notes", ""),
            })
    for org_key, org_auth in sorted((authority.get("organizations") or {}).items()):
        if not isinstance(org_auth, dict):
            continue
        confidence = org_auth.get("confidence") or "unspecified"
        checked_at = org_auth.get("checked_at") or ""
        for field_name, value in sorted(org_auth.items()):
            if field_name in {"confidence", "checked_at", "notes"}:
                continue
            if value in (None, "", []):
                continue
            authority_rows.append({
                "entity_type": "organization",
                "entity_id": org_key,
                "field_name": field_name,
                "field_value": json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value,
                "source_type": "authority_ids.json",
                "confidence": confidence,
                "checked_at": checked_at,
                "notes": org_auth.get("notes", ""),
            })

    with open("analytics_output/field_provenance_authority.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "entity_type", "entity_id", "field_name", "field_value",
            "source_type", "confidence", "checked_at", "notes",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(authority_rows)

    theme_rows = []
    
    # Load LLM classification results
    llm_themes = {}
    try:
        with open("analytics_output/theme_codes_final_v2.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = (str(r["year"]).strip(), str(r["series"]).strip(), str(r["title"]).strip())
                llm_themes[key] = r
    except FileNotFoundError:
        pass
        
    for rec in records:
        title = rec.get("title") or ""
        pres_id = rec.get("presentation_id") or ""
        year = rec.get("year", "")
        series = rec.get("series_label") or rec.get("series_key", "")
        theme = rec.get("theme") or {}
        
        key = (str(year).strip(), str(series).strip(), str(title).strip())
        lr = llm_themes.get(key, {})
        
        theme_rows.append({
            "entity_type": "presentation",
            "entity_id": pres_id,
            "field_name": "theme.code",
            "field_value": theme.get("code") or "",
            "source_type": lr.get("source", "heuristic"),
            "confidence": lr.get("confidence", ""),
            "checked_at": BUILD_DATE,
            "title": title,
            "l1_review_candidate": lr.get("l1", ""),
            "l1_confidence": lr.get("confidence", ""),
            "l3_review_candidate": lr.get("l3", ""),
            "l3_confidence": "",
            "notes": lr.get("why", ""),
        })

    with open("analytics_output/field_provenance_themes.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "entity_type", "entity_id", "field_name", "field_value", "source_type",
            "confidence", "checked_at", "title", "l1_review_candidate", "l1_confidence",
            "l3_review_candidate", "l3_confidence", "notes",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(theme_rows)

    return {
        "biographical_rows": len(bio_rows),
        "authority_rows": len(authority_rows),
        "theme_rows": len(theme_rows),
    }


# ---------------------------------------------------------------------------
# Phase 5: Thematic Classification Review Queue
# Mirrors the keyword rules from scratch/theme_coding_baseline.py.
# Runs automatically during each build so the queue stays up to date.
# ---------------------------------------------------------------------------

# L1 discipline keyword rules (simplified subset for inline use)
_THEME_L1_RULES = {
    "linguistics": [
        r"\bграмматик", r"\bэтимолог", r"\bлексик", r"\bсинтакс", r"\bморфолог",
        r"\bязык", r"\bдиалект", r"\bсанскрит", r"\bимператив", r"\bПанин",
    ],
    "philosophy": [
        r"\bфилософ", r"\bэпистемолог", r"\bмадхьямак", r"\bйогачар", r"\bадвайта",
        r"\bведанта", r"\bньяя", r"\bдаршан", r"\bпратьякша", r"\bпрамана",
    ],
    "literature": [
        r"\bэпос", r"\bМБХ\b", r"\bРамаян", r"\bкавь", r"\bроман", r"\bповес",
        r"\bпоэзи", r"\bпоэтик", r"\bТагор", r"\bфольклор", r"\bлитератур",
    ],
    "history": [
        r"\bистори", r"\bархив", r"\bархео", r"\bэпиграф", r"\bнумизмат",
        r"\bисточник", r"\bдатировк", r"\bпутеш", r"\bколлекци",
    ],
    "religion": [
        r"\bбуддизм", r"\bбудди", r"\bритуал", r"\bиндуи", r"\bхрам",
        r"\bведий", r"\bВеда", r"\bупанишад", r"\bмифолог", r"\bдхарм",
        r"\bшиваит", r"\bтантр", r"\bбхакти",
    ],
    "tibetology": [
        r"\bтибет", r"\bТибет", r"\bМахаян", r"\bКамалашил",
    ],
    "ethnography": [
        r"\bантрополог", r"\bэтнограф", r"\bплемен", r"\bАдиваси",
    ],
    "art_archaeology": [
        r"\bархитектур", r"\bиконограф", r"\bхудожни", r"\bскульпт",
        r"\bживопис", r"\bвизуальност", r"\bЭрмитаж",
    ],
}

_THEME_L3_RULES = {
    "text":      [r"\bтекст", r"\bтрактат", r"\bкоммент", r"\bперевод", r"\bрукопис"],
    "fieldwork": [r"\bполев", r"\bантрополог", r"\bэтнограф", r"\bперформанс"],
    "archive":   [r"\bархив", r"\bбиблиотек", r"\bколлекци", r"\bрукопис"],
    "artefact":  [r"\bархитектур", r"\bСтуп", r"\bпамятник", r"\bскульпт", r"\bиконограф"],
}


def _score_rules(title: str, rules: dict) -> tuple:
    """Return (best_category_or_None, confidence_0_to_1)."""
    if not title:
        return (None, 0.0)
    scores = {}
    for cat, patterns in rules.items():
        hits = sum(1 for p in patterns if re.search(p, title, re.IGNORECASE))
        if hits:
            scores[cat] = hits
    if not scores:
        return (None, 0.0)
    best_cat, best_hits = max(scores.items(), key=lambda x: x[1])
    total = sum(scores.values())
    margin = best_hits / total
    confidence = round(min(1.0, 0.4 + 0.3 * best_hits + 0.3 * margin), 2)
    return (best_cat, confidence)


def generate_theme_review_queue(records: list) -> int:
    """
    Phase 5 — build analytics_output/theme_review_queue.csv from presentation
    records using inline keyword heuristics.  Flags records where:
      - L1 classification is None (unclassified), OR
      - L3 material is None, OR
      - confidence for L1 or L3 is below 0.5

    Returns the number of rows written.
    """
    queue = []
    
    # Load LLM classification results
    llm_themes = {}
    try:
        with open("analytics_output/theme_codes_final_v2.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = (str(r["year"]).strip(), str(r["series"]).strip(), str(r["title"]).strip())
                llm_themes[key] = r
    except FileNotFoundError:
        pass
        
    for rec in records:
        title = rec.get("title") or ""
        pres_id = rec.get("presentation_id") or ""
        year = rec.get("year", "")
        series = rec.get("series_label") or rec.get("series_key", "")
        theme_code = (rec.get("theme") or {}).get("code") or ""
        
        key = (str(year).strip(), str(series).strip(), str(title).strip())
        lr = llm_themes.get(key, {})
        
        l1 = lr.get("l1")
        l3 = lr.get("l3")
        try:
            conf = float(lr.get("confidence") or 0.0)
        except ValueError:
            conf = 0.0

        needs_review = (l1 in (None, "", "unspecified") or l3 in (None, "", "unspecified") or conf < 0.6)

        if needs_review:
            queue.append({
                "presentation_id": pres_id,
                "year": year,
                "series": series,
                "title": title,
                "existing_theme_code": theme_code,
                "l1_baseline": l1 or "",
                "l1_conf": conf,
                "l3_baseline": l3 or "",
                "l3_conf": conf,
                "review_status": "todo",
                "notes": lr.get("why", ""),
            })

    # Sort: unclassified (l1 None) first, then by l1_conf ascending
    queue.sort(key=lambda r: (0 if not r["l1_baseline"] or r["l1_baseline"] == "unspecified" else 1, r["l1_conf"]))

    Path("analytics_output").mkdir(exist_ok=True)
    out_path = "analytics_output/theme_review_queue.csv"
    fieldnames = [
        "presentation_id", "year", "series", "title", "existing_theme_code",
        "l1_baseline", "l1_conf", "l3_baseline", "l3_conf",
        "review_status", "notes",
    ]
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(queue)

    return len(queue)


def generate_data_quality_page(data, authority_stats):

    report = collect_data_quality(data)
    write_text("analytics_output/data_quality_report.json", json.dumps(report, ensure_ascii=False, indent=2))

    t = authority_stats["total_scholars"] or 1
    wikidata_pct = round(authority_stats["total_wikidata"] * 100 / t, 1)
    orcid_pct = round(authority_stats["total_orcid"] * 100 / t, 1)
    viaf_pct = round(authority_stats["total_viaf"] * 100 / t, 1)
    openalex_pct = round(authority_stats["total_openalex"] * 100 / t, 1)
    wikipedia_pct = round(authority_stats["total_wikipedia"] * 100 / t, 1)
    rinc_pct = round(authority_stats["total_rinc"] * 100 / t, 1)
    google_pct = round(authority_stats["total_google_scholar"] * 100 / t, 1)
    vk_pct = round(authority_stats["total_vk"] * 100 / t, 1)
    official_pct = round(authority_stats["total_official_url"] * 100 / t, 1)
    overall_pct = round(authority_stats["scholars_with_any"] * 100 / t, 1)

    rows = []

    # Identifier coverage card
    rows.append(
        f"""
        <article class="card" style="grid-column: span 2;">
            <strong>Identifier Mapping Coverage</strong>
            <div class="meta" style="margin-top: 0.5rem; line-height: 1.8;">
                Wikidata: {authority_stats["total_wikidata"]} ({wikidata_pct}%) &middot;
                ORCID: {authority_stats["total_orcid"]} ({orcid_pct}%) &middot;
                VIAF: {authority_stats["total_viaf"]} ({viaf_pct}%) &middot;
                OpenAlex: {authority_stats["total_openalex"]} ({openalex_pct}%) &middot;
                Wikipedia: {authority_stats["total_wikipedia"]} ({wikipedia_pct}%) &middot;
                РИНЦ/eLIBRARY: {authority_stats["total_rinc"]} ({rinc_pct}%) &middot;
                Google Scholar: {authority_stats["total_google_scholar"]} ({google_pct}%) &middot;
                VK: {authority_stats["total_vk"]} ({vk_pct}%) &middot;
                Official URL: {authority_stats["total_official_url"]} ({official_pct}%)
                <br>
                <strong>Overall Coverage:</strong> {authority_stats["scholars_with_any"]} of {authority_stats["total_scholars"]} scholars mapped ({overall_pct}%)
                <br>
                <a href="analytics_output/authority_coverage.csv" style="font-weight: bold; margin-top: 0.5rem; display: inline-block;">Download Coverage Report (CSV)</a>
            </div>
        </article>
        """
    )

    # Review queue card
    rows.append(
        f"""
        <article class="card">
            <strong>Authority Review Queue</strong>
            <div class="meta" style="margin-top: 0.5rem; line-height: 1.8;">
                Queue Size: {authority_stats["queue_size"]} scholars pending review.
                <br>
                Prioritizes active scholars with no external identifier, missing Latin translations, or initials-only display names.
                <br>
                <a href="analytics_output/authority_review_queue.csv" style="font-weight: bold; margin-top: 0.5rem; display: inline-block;">Download Review Queue (CSV)</a>
            </div>
        </article>
        """
    )

    rows.append(
        """
        <article class="card" style="grid-column: span 2;">
            <strong>Field-level provenance sidecars</strong>
            <div class="meta" style="margin-top: 0.5rem; line-height: 1.8;">
                <a href="analytics_output/field_provenance_biographical.csv">Biographical fields</a> &middot;
                <a href="analytics_output/field_provenance_authority.csv">Authority identifiers</a> &middot;
                <a href="analytics_output/field_provenance_themes.csv">Theme labels</a>
                <br>
                These CSVs expose source, confidence, and checked-date metadata for high-risk derived or curated fields.
            </div>
        </article>
        """
    )

    audit_links = [
        ("Identity alias candidates", "analytics_output/identity_alias_candidates.csv"),
        ("Birth-year gap audit", "analytics_output/birth_year_gap_audit.csv"),
        ("Wikipedia authority candidates", "analytics_output/wikipedia_authority_candidates.csv"),
    ]
    existing_audits = [
        f'<a href="{esc(path)}">{esc(label)}</a>'
        for label, path in audit_links
        if Path(path).exists()
    ]
    if existing_audits:
        rows.append(
            f"""
            <article class="card" style="grid-column: span 2;">
                <strong>Trend audit scripts</strong>
                <div class="meta" style="margin-top: 0.5rem; line-height: 1.8;">
                    {' &middot; '.join(existing_audits)}
                    <br>
                    These queues are generated by curation scripts and expose recurring identity, birth-year, and Wikipedia-authority gaps.
                </div>
            </article>
            """
        )

    for check in report["checks"]:
        rows.append(
            f"""
            <article class="card">
                <strong>{esc(check["label"])}</strong>
                <div class="meta">Status: {esc(check["status"])} · Severity: {esc(check["severity"])} · Count: {esc(check["count"])}</div>
            </article>
            """
        )

    sample_sections = []
    for check_id, samples in report["samples"].items():
        if not samples:
            continue
        sample_items = []
        for sample in samples[:10]:
            sample_items.append(f"<li>{esc(json.dumps(sample, ensure_ascii=False))}</li>")
        sample_sections.append(f"<h2>{esc(check_id)}</h2><ul>{''.join(sample_items)}</ul>")

    body = f"""
        <header>
            <h1>Data quality</h1>
            <p>Automated checks for join integrity, missing metadata, identity normalization, and review queues.</p>
        </header>
        <section class="grid">{''.join(rows)}</section>
        <h2>Machine-readable report</h2>
        <p><a href="analytics_output/data_quality_report.json">analytics_output/data_quality_report.json</a></p>
        {''.join(sample_sections)}
    """
    write_text(
        "data-quality.html",
        page_shell(
            f"Data quality | {SITE_NAME}",
            "Automated quality checks and review samples for the Indology Scholars archive.",
            "data-quality.html",
            body,
            [page_data("Data quality", "Automated quality checks and review samples.", "data-quality.html"), make_breadcrumbs([("Home", ""), ("Data quality", "data-quality.html")])],
        ),
    )


def generate_404_page():
    body = """
        <header>
            <h1>Page not found</h1>
            <p>The archive may have merged an older profile URL or moved a generated page. Search the static index or return to the dashboard.</p>
        </header>
        <section class="list">
            <article class="card"><strong><a href="/IndologyScholars/search.html">Search the archive</a></strong><div class="meta">Scholar profiles, talks, cities, institutions, and themes.</div></article>
            <article class="card"><strong><a href="/IndologyScholars/IndologyArchive/">INDOLOGY-L Archive Atlas</a></strong><div class="meta">Standalone metadata atlas of the public INDOLOGY mailing-list archive.</div></article>
            <article class="card"><strong><a href="/IndologyScholars/s/">Browse scholars</a></strong><div class="meta">Canonical generated profile index.</div></article>
            <article class="card"><strong><a href="/IndologyScholars/">Dashboard</a></strong><div class="meta">Interactive overview and filters.</div></article>
        </section>
        <script>
        const indologyArchivePath = '/IndologyScholars/IndologyArchive';
        if (location.pathname === indologyArchivePath) {
            location.replace(`${indologyArchivePath}/${location.search}${location.hash}`);
        }
        const lastPart = decodeURIComponent(location.pathname.split('/').filter(Boolean).pop() || '');
        if (lastPart) {
            const query = lastPart.replace(/\\.html$/i, '').replace(/[-_]+/g, ' ');
            const link = document.createElement('p');
            const anchor = document.createElement('a');
            anchor.href = `/IndologyScholars/search.html?q=${encodeURIComponent(query)}`;
            anchor.textContent = `Search for "${query}"`;
            link.appendChild(anchor);
            document.querySelector('header').appendChild(link);
        }
        </script>
    """
    write_text(
        "404.html",
        page_shell(
            f"Page not found | {SITE_NAME}",
            "Search or browse the Indology Scholars archive after a missing page.",
            "404.html",
            body,
            page_data("Page not found", "Search or browse the archive after a missing page.", "404.html", "WebPage"),
            robots="noindex, follow",
        ),
    )


def generate_english_landing(data):
    summary = data.get("summary", {})
    body = f"""
        <header>
            <h1>Russian Indological Research Archive</h1>
            <p>A static and reusable digital humanities archive of Zograf Readings and Roerich Readings conference programs, scholar profiles, presentations, affiliations, cities, institutions, and broad research themes.</p>
        </header>
        <section class="grid">
            <article class="card"><strong>{esc(summary.get("total_scholars", 0))}</strong><div class="meta">canonical scholar profiles</div></article>
            <article class="card"><strong>{esc(summary.get("total_presentations", 0))}</strong><div class="meta">presentation-person records</div></article>
            <article class="card"><strong>{esc(summary.get("start_year", 2004))}-{esc(summary.get("end_year", 2025))}</strong><div class="meta">temporal coverage</div></article>
        </section>
        <h2>Explore</h2>
        <section class="grid">
            <article class="card"><strong><a href="findings/">Main Findings</a></strong><div class="meta">Interpretive layer from the latest article: overlap, themes, micro-cases, videos, and source caveats.</div></article>
            <article class="card"><strong><a href="topics/">Named Texts</a></strong><div class="meta">Stable topic pages for presentations mentioning the Ramayana and Mahabharata.</div></article>
            <article class="card"><strong><a href="generations/">Generations</a></strong><div class="meta">Named birth cohorts from the Vasilkov generation to the Tolchelnikov generation.</div></article>
            <article class="card"><strong><a href="s/">Scholar Profiles</a></strong><div class="meta">Canonical generated pages with presentations, affiliations, themes, and related scholars.</div></article>
            <article class="card"><strong><a href="conferences/">Conference Indexes</a></strong><div class="meta">Year-by-year Zograf Readings and Roerich Readings pages.</div></article>
            <article class="card"><strong><a href="search.html">Search</a></strong><div class="meta">Static search across people, talks, cities, institutions, and themes.</div></article>
            <article class="card"><strong><a href="IndologyArchive/">INDOLOGY-L Archive Atlas</a></strong><div class="meta">Standalone metadata atlas of the public INDOLOGY mailing-list archive: topics, threads, reply evidence, curation, and reusable data.</div></article>
            <article class="card"><strong><a href="findings/renou.html">Renou Layer</a></strong><div class="meta">Conference-title state/register finding aid using the Renou I-V axis and register lattice.</div></article>
            <article class="card"><strong><a href="findings/renou-comparison.html">Renou Comparison</a></strong><div class="meta">Conference presentations compared with INDOLOGY mailing-list messages and threads by Renou state/register.</div></article>
            <article class="card"><strong><a href="gumilyov/">Gumilyov Scale</a></strong><div class="meta">Presentation-level scale of generalization: micro, regional, and global.</div></article>
            <article class="card"><strong><a href="videos/">YouTube Videos</a></strong><div class="meta">Full playlist inventory and mapped presentation recordings; mapped talks also carry a Video badge.</div></article>
            <article class="card"><strong><a href="networks.html">Networks</a></strong><div class="meta">Participation and co-presence networks.</div></article>
            <article class="card"><strong><a href="download-data.html">Download Data</a></strong><div class="meta">SQLite, generated JSON/JS payloads, citation metadata, and analytics exports.</div></article>
            <article class="card"><strong><a href="methodology.html">Methodology</a></strong><div class="meta">Pipeline, source material, normalization, and generated outputs.</div></article>
            <article class="card"><strong><a href="how-to-cite.html">How To Cite</a></strong><div class="meta">Citation guidance and machine-readable citation files.</div></article>
        </section>
    """
    structured = [
        page_data(
            "Russian Indological Research Archive",
            "English entry point for the Indology Scholars archive.",
            "en.html",
            "AboutPage",
        ),
        make_breadcrumbs([("Home", ""), ("English", "en.html")]),
    ]
    write_text(
        "en.html",
        page_shell(
            f"Russian Indological Research Archive | {SITE_NAME}",
            "English entry point for the Indology Scholars conference archive and dataset.",
            "en.html",
            body,
            structured,
            extra_head=f'\n    <link rel="alternate" hreflang="ru" href="{site_url("")}">\n    <link rel="alternate" hreflang="en" href="{site_url("en.html")}">',
            language="en",
        ),
    )


def generate_findings_page(data, records):
    summary = data.get("summary", {})
    records_by_id = presentation_records_by_id(records)
    unique_records = list(records_by_id.values())

    total_scholars = summary.get("total_scholars", 220)
    unique_presentations = summary.get("unique_presentations", summary.get("presentation_rows", 895))
    author_participations = summary.get("author_participations", summary.get("total_presentations", 899))
    video_presentations = sum(1 for talk in unique_records if talk.get("videos"))
    video_author_cards = sum(1 for talk in records if talk.get("videos"))
    youtube_rows = len(load_youtube_rows()) or 178
    classification_path = Path("article/hypothesis_output/expanded_classification_summary.json")
    classification = json.loads(classification_path.read_text(encoding="utf-8")) if classification_path.exists() else {}
    scale = classification.get("gumilyov_scale", {})
    g1_count = int(scale.get("1", 0) or 0)
    g3_count = int(scale.get("3", 0) or 0)
    number_path = Path("article/hypothesis_output/ppv_numbers_snapshot.json")
    number_snapshot = json.loads(number_path.read_text(encoding="utf-8")) if number_path.exists() else {}
    number_series = number_snapshot.get("series", {})
    zograf_scholars = int(number_series.get("Zograf", {}).get("unique_scholars", 0) or 0)
    roerich_scholars = int(number_series.get("Roerich", {}).get("unique_scholars", 0) or 0)
    appendix = {
        row.get("key", ""): row.get("value", "")
        for row in load_csv_rows("article/hypothesis_output/appendix_g_summary.csv")
    }
    overlap = int(float(appendix.get("H1_overlap_observed", summary.get("overlap_scholars", 0)) or 0))
    expected_overlap = float(appendix.get("H1_overlap_expected_mean", 0) or 0)
    z_city_only = appendix.get("H4_zograf_cityonly_pct", "")
    r_city_only = appendix.get("H4_roerich_cityonly_pct", "")
    classified_rows = load_csv_rows("analytics_output/expanded_classification_deepseek.csv")
    period_by_series = defaultdict(Counter)
    for row in classified_rows:
        period_by_series[row.get("series", "")][row.get("period_l2", "")] += 1
    z_periods = period_by_series["Zograf Readings"]
    r_periods = period_by_series["Roerich Readings"]
    z_period_total = sum(z_periods.values()) or 1
    r_period_total = sum(r_periods.values()) or 1
    z_classical_medieval = round(100 * (z_periods["classical"] + z_periods["medieval"]) / z_period_total, 1)
    r_classical_medieval = round(100 * (r_periods["classical"] + r_periods["medieval"]) / r_period_total, 1)

    cards = [
        (
            "Слабое пересечение площадок",
            f"{overlap} / {expected_overlap:.1f}",
            f"На обеих площадках выступали {overlap} ученых, тогда как перестановочная модель при той же индивидуальной активности ожидает {expected_overlap:.1f}. Это главный количественный результат: поле связано, но межплощадочная проницаемость намного ниже простого ожидания.",
        ),
        (
            "Две разные публичные среды",
            f"{zograf_scholars} / {roerich_scholars}",
            "Зографские чтения шире по кругу участников, Рериховские компактнее и плотнее по ядру. Это не доказательство скрытого фильтра, а описание публично наблюдаемой структуры программ.",
        ),
        (
            "Тематическая асимметрия",
            f"{r_classical_medieval}% / {z_classical_medieval}%",
            f"В Рериховских чтениях классический и средневековый материал занимает {r_classical_medieval}% докладов, в Зографских - {z_classical_medieval}%. Различие видно не только социально, но и тематически.",
        ),
        (
            "Городская метка не равна месту работы",
            f"{z_city_only}% / {r_city_only}%",
            "В Зографских программах город вместо учреждения опубликован значительно чаще, чем в Рериховских. Поэтому городской фильтр показывает публичную репрезентацию, а не автоматически занятость участника.",
        ),
        (
            "Микрокейс как нормальный жанр",
            f"{g1_count} / {unique_presentations}",
            f"После полного DeepSeek-аудита шкала Гумилева показывает доминирование докладов об отдельном тексте, авторе, термине или локальном сюжете. Глобальных G3-заголовков осталось {g3_count}; их связь со старшим поколением не подтвердилась.",
        ),
        (
            "Видео - слой проверки, не вся выборка",
            f"{video_presentations} доклада",
            f"В базе есть прямые видеоссылки для {video_presentations} уникальных докладов ({video_author_cards} авторских карточек) при {youtube_rows} строках YouTube-инвентаря. Видео полезно для проверки конкретных выступлений, но не заменяет полный корпус программ.",
        ),
    ]
    card_html = []
    for title, metric, text in cards:
        card_html.append(
            f"""
            <article class="card">
                <strong>{esc(title)}</strong>
                <div class="metric">{esc(metric)}</div>
                <div class="meta">{esc(text)}</div>
            </article>
            """
        )

    def as_float(value, default=0.0):
        try:
            return float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            return default

    def as_int(value, default=0):
        try:
            return int(float(str(value).strip().replace(",", ".")))
        except (TypeError, ValueError):
            return default

    workup_path = Path("article/hypothesis_output/hypothesis_workup.md")
    workup_text = workup_path.read_text(encoding="utf-8") if workup_path.exists() else ""

    def extract_float(pattern, default):
        match = re.search(pattern, workup_text, flags=re.DOTALL)
        return as_float(match.group(1), default) if match else default

    h8_newcomer_match = re.search(
        r"newcomer rate\).*?([0-9.]+)% \(([^)]+)\).*?([0-9.]+)% \(([^)]+)\).*?p=([0-9.]+)",
        workup_text,
        flags=re.DOTALL,
    )
    if h8_newcomer_match:
        h8_old_rate = as_float(h8_newcomer_match.group(1), 24.9)
        h8_old_n = h8_newcomer_match.group(2)
        h8_new_rate = as_float(h8_newcomer_match.group(3), 23.1)
        h8_new_n = h8_newcomer_match.group(4)
        h8_newcomer_p = as_float(h8_newcomer_match.group(5), 0.7603)
    else:
        h8_old_rate, h8_old_n = 24.9, "194/780"
        h8_new_rate, h8_new_n = 23.1, "27/117"
        h8_newcomer_p = 0.7603
    h8_l1_p = extract_float(r"Тематический дрейф L1 .*?p=([0-9.]+)", 0.8463)
    h8_l2_p = extract_float(r"Тематический дрейф L2 .*?p=([0-9.]+)", 0.2619)

    h10_core_rate = extract_float(r"ядра.*?: ([0-9.]+)%", 2.6)
    h10_periphery_rate = extract_float(r"периферии.*?: ([0-9.]+)%", 5.7)
    h10_fisher_p = extract_float(r"Фишера.*?: p=([0-9.]+)", 0.0153)
    h10_rho = extract_float(r"rho=([0-9.]+)", 0.276)

    metrics_ci = load_csv_rows("article/hypothesis_output/appendix_g_metrics_ci.csv")
    z_once = as_float(metrics_ci[0].get("point"), 45.7) if len(metrics_ci) > 0 else 45.7
    z_retention = as_float(metrics_ci[1].get("point"), 54.3) if len(metrics_ci) > 1 else 54.3
    z_core = as_float(metrics_ci[2].get("point"), 31.2) if len(metrics_ci) > 2 else 31.2
    r_once = as_float(metrics_ci[4].get("point"), 35.8) if len(metrics_ci) > 4 else 35.8
    r_retention = as_float(metrics_ci[5].get("point"), 64.2) if len(metrics_ci) > 5 else 64.2
    r_core = as_float(metrics_ci[6].get("point"), 33.0) if len(metrics_ci) > 6 else 33.0

    geo_distribution = {
        row.get("city", ""): row
        for row in load_csv_rows("article/hypothesis_output/geographic_presentation_distribution.csv")
    }
    geo_retention = {
        row.get("city", ""): row
        for row in load_csv_rows("article/hypothesis_output/geographic_speaker_retention.csv")
    }
    z_spb = as_float(geo_distribution.get("SPb", {}).get("zograf_pct"), 32.2)
    z_moscow = as_float(geo_distribution.get("Moscow", {}).get("zograf_pct"), 30.8)
    r_spb = as_float(geo_distribution.get("SPb", {}).get("roerich_pct"), 6.9)
    r_moscow = as_float(geo_distribution.get("Moscow", {}).get("roerich_pct"), 54.5)
    regions_retention = as_float(geo_retention.get("Regions/Foreign", {}).get("retention_pct"), 31.7)
    moscow_retention = as_float(geo_retention.get("Moscow", {}).get("retention_pct"), 63.1)
    spb_retention = as_float(geo_retention.get("SPb", {}).get("retention_pct"), 64.6)

    video_status = {
        row.get("status", ""): as_int(row.get("videos"), 0)
        for row in load_csv_rows("article/hypothesis_output/video_mapping_status.csv")
    }
    online_rows = load_csv_rows("analytics_output/online_share_by_year.csv")
    online_by_event = {row.get("event_id", ""): row for row in online_rows}
    z2020_online = as_int(online_by_event.get("E2020", {}).get("n_online"), 44)
    z2020_total = z2020_online + as_int(online_by_event.get("E2020", {}).get("n_offline"), 0)
    z2020_share = as_float(online_by_event.get("E2020", {}).get("online_share_pct"), 100.0)
    z2025_share = as_float(online_by_event.get("E2025", {}).get("online_share_pct"), 26.8)
    z2026_share = as_float(online_by_event.get("E2026", {}).get("online_share_pct"), 1.7)
    online_repeaters = len(load_csv_rows("analytics_output/online_repeaters_2020_plus.csv"))

    session_bridges = load_csv_rows("article/hypothesis_output/network_bridges_session.csv")
    top_session_names = ", ".join(row.get("display_name", "") for row in session_bridges[:3])
    institution_bridges = load_csv_rows("article/hypothesis_output/institution_bridge_summary.csv")[:3]
    top_institution_text = "; ".join(f"{row.get('affiliation_group')}={row.get('cross_cohort_people')}" for row in institution_bridges)

    bridges_data = []
    scholar_slug_by_id = {s.get("id"): s.get("url_slug") for s in data.get("scholars", [])}
    scholar_aff_by_id = {}
    for s in data.get("scholars", []):
        affs = s.get("all_affiliations") or []
        scholar_aff_by_id[s.get("id")] = affs[0] if affs else "Не указана"

    for row in load_csv_rows("article/hypothesis_output/network_bridges.csv"):
        pid = row.get("person_id")
        if not pid:
            continue
        z_talks = int(row.get("zograf") or 0)
        r_talks = int(row.get("roerich") or 0)
        total = int(row.get("total_participations") or 0)
        betweenness = float(row.get("betweenness") or 0.0)
        balance = float(row.get("balance") or 0.0)
        slug = scholar_slug_by_id.get(pid, pid)
        display_name = row.get("display_name")
        group = row.get("series_attended")
        aff = scholar_aff_by_id.get(pid, "Не указана")
        bridges_data.append({
            "id": pid,
            "name": display_name,
            "slug": slug,
            "z": z_talks,
            "r": r_talks,
            "total": total,
            "b": betweenness,
            "bal": balance,
            "g": group,
            "aff": aff
        })

    def bar_row(label_ru, label_en, value, max_value=100.0, value_label=None, note_ru="", note_en=""):
        numeric = as_float(value, 0.0)
        maximum = max(as_float(max_value, 100.0), 0.001)
        width = max(0.0, min(100.0, 100.0 * numeric / maximum))
        if value_label is None:
            value_label = f"{numeric:.1f}"
        note_html = ""
        if note_ru or note_en:
            note_html = f'<div class="viz-note bilingual-text" data-ru="{esc(note_ru)}" data-en="{esc(note_en)}">{esc(note_ru)}</div>'
        return (
            '<div class="viz-row">'
            f'<div class="viz-label"><span class="bilingual-text" data-ru="{esc(label_ru)}" data-en="{esc(label_en)}">{esc(label_ru)}</span><b>{esc(value_label)}</b></div>'
            f'<div class="viz-track" aria-hidden="true"><span style="width:{width:.1f}%"></span></div>'
            f"{note_html}</div>"
        )

    def finding_card(title_ru, title_en, metric, text_ru, text_en, visual="", note_ru="", note_en=""):
        visual_html = f'<div class="viz-stack">{visual}</div>' if visual else ""
        note_html = ""
        if note_ru or note_en:
            note_html = f'<div class="viz-note bilingual-text" data-ru="{esc(note_ru)}" data-en="{esc(note_en)}">{esc(note_ru)}</div>'
        return (
            '<article class="card finding-card">'
            f'<strong class="bilingual-text" data-ru="{esc(title_ru)}" data-en="{esc(title_en)}">{esc(title_ru)}</strong>'
            f'<div class="metric">{esc(metric)}</div>'
            f'<div class="meta bilingual-text" data-ru="{esc(text_ru)}" data-en="{esc(text_en)}">{esc(text_ru)}</div>'
            f'{visual_html}{note_html}'
            '</article>'
        )

    # Calculate collaboration and retention metrics dynamically
    pres_author_counts = defaultdict(int)
    for record in records:
        pres_id = record.get("presentation_id")
        if pres_id:
            pres_author_counts[pres_id] += 1

    scholar_cities = {}
    scholar_years = defaultdict(set)
    scholar_talks = defaultdict(list)
    scholar_names = {}

    for record in records:
        pid = record.get("person_id")
        if not pid:
            continue
        scholar_names[pid] = record.get("display_name") or record.get("name") or ""
        year = record.get("year")
        if year:
            try:
                scholar_years[pid].add(int(year))
            except ValueError:
                pass
        pres_id = record.get("presentation_id")
        if pres_id:
            scholar_talks[pid].append(pres_id)
        
        # Get city
        affiliation = record.get("affiliation") or ""
        aff_low = affiliation.lower()
        if "санкт-петербург" in aff_low or "спб" in aff_low or "ленинград" in aff_low:
            scholar_cities[pid] = "Санкт-Петербург"
        elif "москва" in aff_low or "мгу" in aff_low or "ив ран" in aff_low or "вшэ" in aff_low:
            scholar_cities[pid] = "Москва"
        elif pid not in scholar_cities:
            scholar_cities[pid] = "Регионы / Ино"

    scholars_stats = []
    for pid in scholar_names.keys():
        city = scholar_cities.get(pid, "Регионы / Ино")
        years_seen = scholar_years[pid]
        talks_list = scholar_talks[pid]
        returned_status = len(years_seen) >= 2
        has_collab = any(pres_author_counts[tid] > 1 for tid in talks_list)
        scholars_stats.append({
            "city": city,
            "returned": returned_status,
            "has_collab": has_collab
        })

    grouped_counts = defaultdict(lambda: {"total": 0, "returned": 0})
    for item in scholars_stats:
        key = (item["city"], item["has_collab"])
        grouped_counts[key]["total"] += 1
        if item["returned"]:
            grouped_counts[key]["returned"] += 1

    def get_rate(city, has_collab):
        stats_val = grouped_counts[(city, has_collab)]
        if stats_val["total"] > 0:
            return round(100 * stats_val["returned"] / stats_val["total"], 1), stats_val["total"]
        return 0.0, 0

    spb_solo_rate, spb_solo_n = get_rate("Санкт-Петербург", False)
    spb_collab_rate, spb_collab_n = get_rate("Санкт-Петербург", True)
    moscow_solo_rate, moscow_solo_n = get_rate("Москва", False)
    moscow_collab_rate, moscow_collab_n = get_rate("Москва", True)
    regions_solo_rate, regions_solo_n = get_rate("Регионы / Ино", False)
    regions_collab_rate, regions_collab_n = get_rate("Регионы / Ино", True)

    checked_cards = [
        finding_card(
            "H8. Смена оргкомитета: значимого сдвига нет",
            "H8. Organizing Committee Change: No Significant Shift",
            f"p={h8_newcomer_p:.4f}",
            "После сверки H8 можно показывать как отрицательный или осторожный результат: приток новичков, L1 и L2 не меняются статистически значимо.",
            "Following H8 verification, this can be shown as a negative or cautious result: the influx of newcomers, L1, and L2 do not change with statistical significance.",
            bar_row("Новички до 2024", "Newcomers before 2024", h8_old_rate, 30, f"{h8_old_rate:.1f}% ({h8_old_n})")
            + bar_row("Новички 2025-2026", "Newcomers 2025-2026", h8_new_rate, 30, f"{h8_new_rate:.1f}% ({h8_new_n})"),
            f"p новичков={h8_newcomer_p:.4f}; p L1={h8_l1_p:.4f}; p L2={h8_l2_p:.4f}.",
            f"p newcomers={h8_newcomer_p:.4f}; p L1={h8_l1_p:.4f}; p L2={h8_l2_p:.4f}."
        ),
        finding_card(
            "H10. Сериализация редка и не сильнее у ядра",
            "H10. Serialization is Rare and Not Stronger at the Core",
            f"{h10_core_rate:.1f}% / {h10_periphery_rate:.1f}%",
            "Сильная версия о том, что ядро чаще дробит темы на серии, не поддержана: относительная доля выше у периферии, хотя абсолютное число серий растет с общей активностью.",
            "The strong version that the core splits topics into series more often is not supported: the relative share is higher in the periphery, although the absolute number of series grows with general activity.",
            bar_row("Ядро >=5 докладов", "Core >=5 presentations", h10_core_rate, 6, f"{h10_core_rate:.1f}%")
            + bar_row("Периферия <5 докладов", "Periphery <5 presentations", h10_periphery_rate, 6, f"{h10_periphery_rate:.1f}%"),
            f"Fisher p={h10_fisher_p:.4f}; Spearman rho={h10_rho:.3f}.",
            f"Fisher p={h10_fisher_p:.4f}; Spearman rho={h10_rho:.3f}."
        ),
        finding_card(
            "H7+H9. Соавторство и возвращаемость авторов",
            "H7+H9. Co-authorship and Author Retention",
            f"SPb: {spb_collab_rate}% / Москва: {moscow_collab_rate}%",
            "Соавторы в мегаполисах возвращаются чаще соло-участников. Региональные же соавторы остаются изолированными.",
            "Co-authors in metropolitan areas return more often than solo participants. Regional co-authors remain isolated.",
            bar_row("СПб: соавторы (коллаб)", "SPb: co-authors (collab)", spb_collab_rate, 100, f"{spb_collab_rate}% (N={spb_collab_n})")
            + bar_row("СПб: соло-авторы", "SPb: solo authors", spb_solo_rate, 100, f"{spb_solo_rate}% (N={spb_solo_n})")
            + bar_row("Москва: соавторы (коллаб)", "Moscow: co-authors (collab)", moscow_collab_rate, 100, f"{moscow_collab_rate}% (N={moscow_collab_n})")
            + bar_row("Москва: соло-авторы", "Moscow: solo authors", moscow_solo_rate, 100, f"{moscow_solo_rate}% (N={moscow_solo_n})")
            + bar_row("Регионы: соавторы (коллаб)", "Regions: co-authors (collab)", regions_collab_rate, 100, f"{regions_collab_rate}% (N={regions_collab_n})")
            + bar_row("Регионы: соло-авторы", "Regions: solo authors", regions_solo_rate, 100, f"{regions_solo_rate}% (N={regions_solo_n})"),
            "Соавторство крайне редко (27/1350 докладов) и сосредоточено в СПб (16.7% авторов) и Москве (12.8% авторов).",
            "Co-authorship is extremely rare (27/1350 presentations) and concentrated in SPb (16.7% of authors) and Moscow (12.8% of authors)."
        ),
    ]

    hypothesis_cards = [
        finding_card(
            "1. Слабое пересечение площадок",
            "1. Weak Overlap Between Venues",
            f"{overlap} / {expected_overlap:.1f}",
            "Наблюдаемое пересечение намного ниже нулевой модели при сохранении индивидуальной активности.",
            "The observed overlap is significantly lower than the null model while retaining individual activity.",
            bar_row("Наблюдаемое", "Observed", overlap, expected_overlap, str(overlap))
            + bar_row("Ожидание модели", "Model Expectation", expected_overlap, expected_overlap, f"{expected_overlap:.1f}"),
        ),
        finding_card(
            "2. Компактность без обвинения",
            "2. Compactness Without Blame",
            f"{z_retention:.1f}% / {r_retention:.1f}%",
            "Возвращаемость и доля ядра визуализируемы, но bootstrap-различия между площадками не исключают ноль.",
            "Retention and core share are visualizable, but bootstrap differences between venues do not exclude zero.",
            bar_row("Зограф: удержание", "Zograf: retention", z_retention, 70, f"{z_retention:.1f}%")
            + bar_row("Рерих: удержание", "Roerich: retention", r_retention, 70, f"{r_retention:.1f}%")
            + bar_row("Зограф: ядро >=5", "Zograf: core >=5", z_core, 45, f"{z_core:.1f}%")
            + bar_row("Рерих: ядро >=5", "Roerich: core >=5", r_core, 45, f"{r_core:.1f}%"),
            f"Разовые участники: Зограф {z_once:.1f}%, Рерих {r_once:.1f}%.",
            f"One-time participants: Zograf {z_once:.1f}%, Roerich {r_once:.1f}%.",
        ),
        finding_card(
            "3. Тематическая асимметрия",
            "3. Thematic Asymmetry",
            f"{r_classical_medieval}% / {z_classical_medieval}%",
            "Классический и средневековый материал занимает большую долю в Рериховских чтениях, чем в Зографских.",
            "Classical and medieval topics account for a larger share in Roerich Readings compared to Zograf Readings.",
            bar_row("Рерих: classic+medieval", "Roerich: classic+medieval", r_classical_medieval, 80, f"{r_classical_medieval:.1f}%")
            + bar_row("Зограф: classic+medieval", "Zograf: classic+medieval", z_classical_medieval, 80, f"{z_classical_medieval:.1f}%"),
        ),
        finding_card(
            "4. Городская метка не равна месту работы",
            "4. City Label is Not Employment",
            f"{z_city_only}% / {r_city_only}%",
            "Зографские программы гораздо чаще публикуют город вместо учреждения, поэтому город нужен как режим публичной репрезентации, а не как готовая аффилиация.",
            "Zograf programs publish the city instead of institution much more often, hence the city serves as public representation, not employment.",
            bar_row("Зограф: только город", "Zograf: city-only", z_city_only, 75, f"{as_float(z_city_only):.1f}%")
            + bar_row("Рерих: только город", "Roerich: city-only", r_city_only, 75, f"{as_float(r_city_only):.1f}%"),
        ),
        finding_card(
            "5. География и возвращаемость",
            "5. Geography and Retention",
            f"{regions_retention:.1f}%",
            "Региональная метка связана с более низкой наблюдаемой возвращаемостью; сами площадки при этом тянут разные городские профили.",
            "Regional labels correlate with lower observed retention; the venues themselves attract distinct geographical profiles.",
            bar_row("Зограф: Москва", "Zograf: Moscow", z_moscow, 60, f"{z_moscow:.1f}%")
            + bar_row("Рерих: Москва", "Roerich: Moscow", r_moscow, 60, f"{r_moscow:.1f}%")
            + bar_row("Зограф: СПб", "Zograf: SPb", z_spb, 60, f"{z_spb:.1f}%")
            + bar_row("Рерих: СПб", "Roerich: SPb", r_spb, 60, f"{r_spb:.1f}%")
            + bar_row("Регионы/ино: удержание", "Regions/intl: retention", regions_retention, 70, f"{regions_retention:.1f}%"),
            f"Для сравнения: Москва {moscow_retention:.1f}%, СПб {spb_retention:.1f}%.",
            f"For comparison: Moscow {moscow_retention:.1f}%, SPb {spb_retention:.1f}%.",
        ),
        finding_card(
            "6. Микрокейс как основной жанр",
            "6. Micro-Case as the Primary Genre",
            f"{g1_count} / {unique_presentations}",
            "Шкала Гумилева хорошо ложится на сайт: подавляющее большинство заголовков работает на микроуровне, а глобальных G3 очень мало.",
            "The Gumilyov scale fits the site well: the vast majority of titles represent the micro-level, with very few global G3 cases.",
            bar_row("G1 микро", "G1 micro", g1_count, unique_presentations, str(g1_count))
            + bar_row("G2 регион/традиция", "G2 regional/tradition", scale.get("2", 0), unique_presentations, str(scale.get("2", 0)))
            + bar_row("G3 глобально", "G3 global", g3_count, unique_presentations, str(g3_count)),
        ),
        finding_card(
            "7. Видео как проверочный слой",
            "7. Video as a Verification Layer",
            f"{video_presentations} / {youtube_rows}",
            "Видео можно показывать рядом с докладами, но оно остается неполным слоем проверки, а не самостоятельной выборкой для выводов.",
            "Video can be displayed alongside papers, but remains an incomplete verification layer, not a self-sufficient sample.",
            bar_row("Привязано к докладам", "Linked to presentations", video_presentations, youtube_rows, str(video_presentations))
            + bar_row("auto mapping", "auto mapping", video_status.get("auto", 0), youtube_rows, str(video_status.get("auto", 0)))
            + bar_row("needs review", "needs review", video_status.get("needs_review", 0), youtube_rows, str(video_status.get("needs_review", 0))),
            f"Авторских карточек с видео: {video_author_cards}; skip: {video_status.get('skip', 0)}.",
            f"Author cards with video: {video_author_cards}; skip: {video_status.get('skip', 0)}.",
        ),
        finding_card(
            "8. Онлайн-2020 как форматный шок",
            "8. Online-2020 as a Format Shock",
            f"{z2020_online} / {z2020_total}",
            "Онлайн-режим лучше визуализировать как метаданные формата участия: сильный пик 2020 г. не превращается сам по себе в доказанную новую когорту.",
            "Online format is best visualized as participation metadata: the sharp 2020 peak does not automatically signal a new cohort.",
            bar_row("Зограф 2020 онлайн", "Zograf 2020 online", z2020_share, 100, f"{z2020_share:.1f}%")
            + bar_row("Зограф 2025 онлайн", "Zograf 2025 online", z2025_share, 100, f"{z2025_share:.1f}%")
            + bar_row("Зограф 2026 онлайн", "Zograf 2026 online", z2026_share, 100, f"{z2026_share:.1f}%"),
            f"Повторяющихся онлайн-участников после 2020: {online_repeaters}.",
            f"Repeating online participants after 2020: {online_repeaters}.",
        ),
        finding_card(
            "9. Мосты видны лучше через сессии",
            "9. Bridges Are More Visible Via Sessions",
            f"{overlap} человек",
            "Сессионный граф позволяет показать не только общую перекрестную когорту, но и посредников, которых обычная сумма выступлений сглаживает.",
            "The session graph reveals the bridge cohort and specific intermediaries that simple participation totals smooth out.",
            "".join(
                bar_row(
                    row.get("affiliation_group", ""),
                    row.get("affiliation_group", ""),
                    row.get("cross_cohort_people", 0),
                    max(overlap, 1),
                    str(row.get("cross_cohort_people", 0)),
                )
                for row in institution_bridges
            ),
            f"Топ сессионных посредников: {top_session_names}. Институциональные группы: {top_institution_text}.",
            f"Top session intermediaries: {top_session_names}. Institutional groups: {top_institution_text}.",
        ),
    ]

    findings_style = _JINJA_ENV.get_template('findings_style.html').render()

    serialized_bridges = json.dumps(bridges_data, ensure_ascii=False)

    body = _JINJA_ENV.get_template(
        'findings_body.html'
    ).render(
        v000=(str(esc(total_scholars))),
        v001=(str(esc(unique_presentations))),
        v002=(str(esc(author_participations))),
        v003=(str(esc(total_scholars))),
        v004=(str(esc(unique_presentations))),
        v005=(str(esc(author_participations))),
        v006=(str(esc(total_scholars))),
        v007=(str(esc(unique_presentations))),
        v008=(str(esc(author_participations))),
        v009=(str(findings_style)),
        v010=(str(''.join(checked_cards))),
        v011=(str(''.join(hypothesis_cards))),
        v012=(str(esc(total_scholars))),
        v013=(str(esc(unique_presentations))),
        v014=(str(esc(author_participations))),
        v015=(str(esc(total_scholars))),
        v016=(str(esc(unique_presentations))),
        v017=(str(esc(author_participations))),
        v018=(str(esc(total_scholars))),
        v019=(str(esc(unique_presentations))),
        v020=(str(esc(author_participations)))
    )
    
    scatter_js = """
        <script>
            const BRIDGES_DATA = """ + serialized_bridges + _JINJA_ENV.get_template('findings_scatter_js_tail.html').render()
    body = body + scatter_js
    write_text(
        "findings/index.html",
        page_shell(
            f"Главные выводы статьи | {SITE_NAME}",
            "Интерпретационный слой последней статьи: пересечение площадок, тематическая асимметрия, микрокейсы, видео и источниковедческие оговорки.",
            "findings/",
            body,
            [page_data("Главные выводы статьи", "Интерпретационный слой последней статьи.", "findings/"), make_breadcrumbs([("Главная", ""), ("Выводы", "findings/")])],
        ),
    )



def generate_visualisations_page(data, records):
    records_by_id = presentation_records_by_id(records)
    unique_records = list(records_by_id.values())
    summary = data.get("summary", {})
    total_scholars = summary.get("total_scholars", 220)
    unique_presentations = summary.get("unique_presentations", 895)
    author_participations = summary.get("author_participations", 899)

    bridges_data = []
    scholar_slug_by_id = {s.get("id"): s.get("url_slug") for s in data.get("scholars", [])}
    scholar_aff_by_id = {}
    for s in data.get("scholars", []):
        affs = s.get("all_affiliations") or []
        scholar_aff_by_id[s.get("id")] = affs[0] if affs else "Не указана"

    for row in load_csv_rows("article/hypothesis_output/network_bridges.csv"):
        pid = row.get("person_id")
        if not pid:
            continue
        z_talks = int(row.get("zograf") or 0)
        r_talks = int(row.get("roerich") or 0)
        total = int(row.get("total_participations") or 0)
        betweenness = float(row.get("betweenness") or 0.0)
        balance = float(row.get("balance") or 0.0)
        slug = scholar_slug_by_id.get(pid, pid)
        display_name = row.get("display_name")
        group = row.get("series_attended")
        aff = scholar_aff_by_id.get(pid, "Не указана")
        bridges_data.append({
            "id": pid,
            "name": display_name,
            "slug": slug,
            "z": z_talks,
            "r": r_talks,
            "total": total,
            "b": betweenness,
            "bal": balance,
            "g": group,
            "aff": aff
        })

    serialized_bridges = json.dumps(bridges_data, ensure_ascii=False)

    # Fetch affiliation opacity statistics
    from metadata_normalization import load_verified_affiliation_spans, public_affiliation, LOCATION_ONLY_RE
    verified_spans = load_verified_affiliation_spans()
    
    opacity_stats = defaultdict(lambda: {
        "zograf": {"verified": 0, "city_only": 0, "unknown": 0},
        "roerich": {"verified": 0, "city_only": 0, "unknown": 0}
    })
    
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        pp_rows = cursor.execute("""
            SELECT pp.person_id, e.year, es.series_name_en, pp.affiliation_text_raw
            FROM presentation_person pp
            JOIN presentation pr ON pr.presentation_id = pp.presentation_id
            JOIN session s ON s.session_id = pr.session_id
            JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
            JOIN event_day ed ON ed.event_day_id = edv.event_day_id
            JOIN event e ON e.event_id = ed.event_id
            JOIN event_series es ON es.event_series_id = e.event_series_id
        """).fetchall()
        
        for pid, year, series_name_en, raw in pp_rows:
            raw_clean = str(raw or "").strip()
            series = "zograf" if "zograf" in series_name_en.lower() else "roerich"
            
            aff_meta = public_affiliation(pid, year, raw_clean, None, verified_spans)
            basis = aff_meta.get("basis")
            display = aff_meta.get("display")
            
            if basis in ("verified_span", "inferred_continuation"):
                cat = "verified"
            elif display and basis == "programme":
                cat = "verified"
            elif raw_clean and (LOCATION_ONLY_RE.match(raw_clean) or raw_clean.lower() in ("москва", "спб", "санкт-петербург", "пенза", "казань", "обнинск")):
                cat = "city_only"
            else:
                cat = "unknown"
                
            opacity_stats[year][series][cat] += 1
        conn.close()
    except Exception as ex:
        print(f"Error querying affiliation opacity: {ex}")
        
    opacity_data = []
    for y in sorted(opacity_stats.keys()):
        opacity_data.append({
            "year": y,
            "zograf": opacity_stats[y]["zograf"],
            "roerich": opacity_stats[y]["roerich"]
        })
    serialized_opacity = json.dumps(opacity_data, ensure_ascii=False)

    # --- VIS_003 Heatmap Data ---
    heatmap_data = []
    all_years = []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT e.year, es.series_name_en, COUNT(m.media_id)
            FROM presentation p
            JOIN session s ON p.session_id = s.session_id
            JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
            JOIN event_day ed ON edv.event_day_id = ed.event_day_id
            JOIN event e ON ed.event_id = e.event_id
            JOIN event_series es ON e.event_series_id = es.event_series_id
            JOIN media m ON m.attached_to_id = p.presentation_id AND m.attached_to_type = 'presentation'
            WHERE m.media_type = 'video' OR m.media_type = 'youtube'
            GROUP BY e.year, es.series_name_en
        """)
        for year, series, count in cursor.fetchall():
            group = "zograf" if "zograf" in series.lower() else "roerich"
            heatmap_data.append({"y": year, "g": group, "c": count})
            
        cursor.execute("SELECT DISTINCT year FROM event ORDER BY year")
        all_years = [r[0] for r in cursor.fetchall()]
        conn.close()
    except Exception as ex:
        print(f"Error querying heatmap data: {ex}")
        
    serialized_heatmap = json.dumps({"years": all_years, "data": heatmap_data}, ensure_ascii=False)

    # --- VIS_004 Alluvial Data ---
    alluvial_nodes = []
    alluvial_links = []
    try:
        period_theme_links = defaultdict(int)
        theme_meso_links = defaultdict(int)
        with open("analytics_output/expanded_classification_deepseek.csv", encoding="utf-8") as f:
            import csv
            reader = csv.DictReader(f)
            for row in reader:
                period = row.get("period_l2")
                theme = row.get("theme_l1")
                meso = row.get("meso_codes") or row.get("proposed_meso")
                
                if not period or period == "unspecified": period = "Unknown"
                if not theme or theme == "unspecified": theme = "Unknown"
                if not meso or meso == "unspecified": meso = "Other"
                
                meso = meso.split(',')[0].strip()
                period_theme_links[(period, theme)] += 1
                theme_meso_links[(theme, meso)] += 1

        node_indices = {}
        def get_node(name, group):
            key = (name, group)
            if key not in node_indices:
                node_indices[key] = len(alluvial_nodes)
                alluvial_nodes.append({"name": name, "group": group})
            return node_indices[key]

        for (p, t), v in period_theme_links.items():
            if v >= 2:
                alluvial_links.append({"source": get_node(p, "period"), "target": get_node(t, "theme"), "value": v})
        for (t, m), v in theme_meso_links.items():
            if v >= 5:
                alluvial_links.append({"source": get_node(t, "theme"), "target": get_node(m, "meso"), "value": v})
    except Exception as ex:
        print(f"Error reading alluvial data: {ex}")
        
    serialized_alluvial = json.dumps({"nodes": alluvial_nodes, "links": alluvial_links}, ensure_ascii=False)

    # --- VIS_005 Scholar Forest Data ---
    forest_data = []
    top_scholars = []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        # Get top 40 scholars
        cursor.execute("""
            SELECT per.display_name, COUNT(p.presentation_id) as total
            FROM presentation p
            JOIN presentation_person pp ON p.presentation_id = pp.presentation_id
            JOIN person per ON pp.person_id = per.person_id
            GROUP BY per.person_id
            ORDER BY total DESC
            LIMIT 40
        """)
        top_scholars = [row[0] for row in cursor.fetchall()]
        
        # Get counts per year for these scholars
        cursor.execute("""
            SELECT per.display_name, e.year, COUNT(p.presentation_id)
            FROM presentation p
            JOIN presentation_person pp ON p.presentation_id = pp.presentation_id
            JOIN person per ON pp.person_id = per.person_id
            JOIN session s ON p.session_id = s.session_id
            JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
            JOIN event_day ed ON edv.event_day_id = ed.event_day_id
            JOIN event e ON ed.event_id = e.event_id
            WHERE per.display_name IN ({seq})
            GROUP BY per.person_id, e.year
        """.format(seq=','.join(['?']*len(top_scholars))), top_scholars)
        
        for name, year, count in cursor.fetchall():
            forest_data.append({"s": name, "y": year, "c": count})
            
        conn.close()
    except Exception as ex:
        print(f"Error querying forest data: {ex}")
        
    serialized_forest = json.dumps({"scholars": top_scholars, "years": all_years, "data": forest_data}, ensure_ascii=False)

    # --- VIS_006 Thematic Hierarchy Data ---
    hierarchy_data = {"name": "Все доклады", "children": []}
    try:
        # Build tree: Series -> L1 Theme -> Meso
        tree = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        
        with open("analytics_output/expanded_classification_deepseek.csv", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                series = row.get("series")
                theme = row.get("theme_l1")
                meso = row.get("meso_codes") or row.get("proposed_meso")
                
                if not series: series = "Unknown"
                if not theme or theme == "unspecified": theme = "Unknown"
                if not meso or meso == "unspecified": meso = "Other"
                
                series_group = "Zograf" if "zograf" in series.lower() else "Roerich"
                meso = meso.split(',')[0].strip()
                
                tree[series_group][theme][meso] += 1
                
        for s_name, themes in tree.items():
            s_node = {"name": s_name, "children": []}
            for t_name, mesos in themes.items():
                t_node = {"name": t_name, "children": []}
                for m_name, count in mesos.items():
                    if count >= 3: # filter out very small blocks
                        t_node["children"].append({"name": m_name, "value": count})
                if t_node["children"]:
                    s_node["children"].append(t_node)
            if s_node["children"]:
                hierarchy_data["children"].append(s_node)
                
    except Exception as ex:
        print(f"Error querying hierarchy data: {ex}")
        
    serialized_hierarchy = json.dumps(hierarchy_data, ensure_ascii=False)

    # --- VIS_007 Arc Diagram Data ---
    arc_nodes = []
    arc_links = []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT per.display_name, COUNT(p.presentation_id) as total
            FROM presentation p
            JOIN presentation_person pp ON p.presentation_id = pp.presentation_id
            JOIN person per ON pp.person_id = per.person_id
            GROUP BY per.person_id
            ORDER BY total DESC
            LIMIT 50
        """)
        top_50 = [row[0] for row in cursor.fetchall()]
        top_set = set(top_50)
        
        for name in top_50:
            arc_nodes.append({"id": name, "group": 1})
            
        cursor.execute("""
            SELECT p.session_id, per.display_name
            FROM presentation p
            JOIN presentation_person pp ON p.presentation_id = pp.presentation_id
            JOIN person per ON pp.person_id = per.person_id
        """)
        sess_people = defaultdict(set)
        for s_id, name in cursor.fetchall():
            if name in top_set:
                sess_people[s_id].add(name)
                
        edges = defaultdict(int)
        for s_id, people in sess_people.items():
            plist = list(people)
            for i in range(len(plist)):
                for j in range(i+1, len(plist)):
                    p1, p2 = sorted([plist[i], plist[j]])
                    edges[(p1, p2)] += 1
                    
        for (p1, p2), count in edges.items():
            if count >= 2:
                arc_links.append({"source": p1, "target": p2, "value": count})
                
        conn.close()
    except Exception as ex:
        print(f"Error querying arc data: {ex}")
        
    serialized_arc = json.dumps({"nodes": arc_nodes, "links": arc_links}, ensure_ascii=False)

    # --- VIS_010 Geographic Map Data ---
    geo_data = []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT affiliation_text_raw FROM presentation_person WHERE affiliation_text_raw IS NOT NULL AND affiliation_text_raw != ''")
        affs = [row[0] for row in cursor.fetchall()]
        
        cities_meta = {
            "St. Petersburg": {"name_ru": "Санкт-Петербург", "name_en": "St. Petersburg", "lat": 59.9343, "lon": 30.3351, "keys": ["спб", "санкт", "петербург", "st. petersburg", "petersburg", "ленинград", "spb"]},
            "Moscow": {"name_ru": "Москва", "name_en": "Moscow", "lat": 55.7558, "lon": 37.6173, "keys": ["москва", "moscow", "мгу", "ив ран", "вшэ"]},
            "Yekaterinburg": {"name_ru": "Екатеринбург", "name_en": "Yekaterinburg", "lat": 56.8389, "lon": 60.6057, "keys": ["екатеринбург", "урфу", "екб", "ekaterinburg"]},
            "Kazan": {"name_ru": "Казань", "name_en": "Kazan", "lat": 55.7887, "lon": 49.1221, "keys": ["казань", "kazan"]},
            "Hamburg": {"name_ru": "Гамбург", "name_en": "Hamburg", "lat": 53.5511, "lon": 9.9937, "keys": ["гамбург", "hamburg"]},
            "Novosibirsk": {"name_ru": "Новосибирск", "name_en": "Novosibirsk", "lat": 55.0084, "lon": 82.9357, "keys": ["новосибирск", "novosibirsk"]},
            "Elista": {"name_ru": "Элиста", "name_en": "Elista", "lat": 46.3078, "lon": 44.2558, "keys": ["элиста", "elista", "калм"]},
            "Kyiv": {"name_ru": "Киев", "name_en": "Kyiv", "lat": 50.4501, "lon": 30.5234, "keys": ["киев", "kyiv", "kiev"]},
            "Vienna": {"name_ru": "Вена", "name_en": "Vienna", "lat": 48.2082, "lon": 16.3738, "keys": ["вена", "vienna"]},
            "Delhi": {"name_ru": "Дели", "name_en": "Delhi", "lat": 28.6139, "lon": 77.2090, "keys": ["дели", "delhi"]},
            "Ulan-Ude": {"name_ru": "Улан-Удэ", "name_en": "Ulan-Ude", "lat": 51.8292, "lon": 107.6067, "keys": ["улан-удэ", "ulan-ude", "имбт", "бнц"]}
        }
        
        city_counts = defaultdict(int)
        for aff in affs:
            low = aff.lower()
            for city_key, meta in cities_meta.items():
                if any(k in low for k in meta["keys"]):
                    city_counts[city_key] += 1
                    break
                    
        for city_key, count in city_counts.items():
            meta = cities_meta[city_key]
            geo_data.append({
                "city": city_key,
                "name_ru": meta["name_ru"],
                "name_en": meta["name_en"],
                "lat": meta["lat"],
                "lon": meta["lon"],
                "count": count
            })
        conn.close()
    except Exception as ex:
        print(f"Error querying geo data: {ex}")
    serialized_geo = json.dumps(geo_data, ensure_ascii=False)

    # --- VIS_011 Keyword Bubble Cloud Data ---
    bubble_data = []
    try:
        import csv
        c = defaultdict(int)
        with open("analytics_output/expanded_classification_deepseek.csv", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                val = row.get("meso_codes")
                if val:
                    for code in val.split('|'):
                        c[code.strip()] += 1
                        
        # clean names mapping
        clean_names = {
            "buddhist_studies": {"ru": "Буддология", "en": "Buddhist Studies"},
            "philosophy_epistemology": {"ru": "Философия и эпистемология", "en": "Philosophy & Epistemology"},
            "vedic_studies": {"ru": "Ведийские исследования", "en": "Vedic Studies"},
            "comparative_analysis": {"ru": "Сравнительный анализ", "en": "Comparative Analysis"},
            "tibetology_himalaya": {"ru": "Тибетология и Гималаи", "en": "Tibetology & Himalayas"},
            "epic_ramayana_mahabharata": {"ru": "Эпос (Рамаяна/Махабхарата)", "en": "Epic (Ramayana/Mahabharata)"},
            "dravidology_south_india": {"ru": "Дравидология и Южная Индия", "en": "Dravidology & South India"},
            "history_of_indology": {"ru": "История индологии", "en": "History of Indology"},
            "visual_material_culture": {"ru": "Визуальная культура", "en": "Visual Culture"},
            "ritual_studies": {"ru": "Исследования ритуалов", "en": "Ritual Studies"},
            "bengal": {"ru": "Бенгалистика", "en": "Bengali Studies"},
            "bhakti_vaishnava": {"ru": "Бхакти и вишнуизм", "en": "Bhakti & Vaishnavism"},
            "sanskrit_grammar_panini": {"ru": "Санскритская грамматика", "en": "Sanskrit Grammar"},
            "ethnography_performance": {"ru": "Этнография и театр", "en": "Ethnography & Performance"},
            "literary_studies": {"ru": "Литературоведение", "en": "Literary Studies"},
            "nepal_newar_kathmandu": {"ru": "Непал и долина Катманду", "en": "Nepal & Kathmandu"},
            "manuscripts_epigraphy": {"ru": "Рукописи и эпиграфика", "en": "Manuscripts & Epigraphy"},
            "translation_reception": {"ru": "Перевод и рецепция", "en": "Translation & Reception"},
            "modern_society_politics": {"ru": "Политика и общество", "en": "Politics & Society"},
            "colonial_encounters": {"ru": "Колониальный период", "en": "Colonial Encounters"}
        }
        
        for k, v in c.items():
            if k in clean_names:
                bubble_data.append({
                    "id": k,
                    "name_ru": clean_names[k]["ru"],
                    "name_en": clean_names[k]["en"],
                    "value": v
                })
    except Exception as ex:
        print(f"Error querying bubble data: {ex}")
    serialized_bubble = json.dumps(bubble_data, ensure_ascii=False)






    findings_style = _JINJA_ENV.get_template('visualisations_style.html').render()

    # ===================== EXTENDED GALLERY DATA (VIS_008 – VIS_015) =====================
    def _gf(v, d=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    def _gi(v, d=0):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return d

    def _series_key(name):
        return "zograf" if "zograf" in (name or "").lower() else "roerich"

    # VIS_008 — Demography ribbon (median age + p25–p75 band over time)
    demography_data = []
    for row in load_csv_rows("analytics_output/age_cohort_trend.csv"):
        demography_data.append({
            "series": _series_key(row.get("series")),
            "year": _gi(row.get("year")),
            "avg": _gf(row.get("avg_age")),
            "median": _gf(row.get("median_age")),
            "p25": _gf(row.get("p25_age")),
            "p75": _gf(row.get("p75_age")),
            "min": _gf(row.get("min_age")),
            "max": _gf(row.get("max_age")),
            "n": _gi(row.get("n_speakers_with_age")),
        })
    serialized_demography = json.dumps(demography_data, ensure_ascii=False)

    # Product-limit (Kaplan–Meier) estimator, shared by VIS_009 and VIS_044.
    def _km_curve(observations):
        """[(t, S(t))...] from (duration, event) pairs; censored observations
        leave the risk set without producing a drop."""
        observations = sorted(observations)
        n_at_risk = len(observations)
        points = [(0, 1.0)]
        survival = 1.0
        idx = 0
        while idx < len(observations):
            t = observations[idx][0]
            events = removed = 0
            while idx < len(observations) and observations[idx][0] == t:
                events += observations[idx][1]
                removed += 1
                idx += 1
            if events and n_at_risk:
                survival *= 1 - events / n_at_risk
                points.append((t, survival))
            n_at_risk -= removed
        return points

    # VIS_009 — Cohort survival curves, censoring-aware Kaplan–Meier.
    # Each line is one debut-year cohort within a single series, so the
    # per-cohort attrition shape stays visible. Duration is the span between a
    # scholar's first and last appearance in that series; a scholar last seen
    # in the series' final observable window is right-censored, not counted as
    # a departure. This replaces the earlier prevalence-at-delta curve (fed
    # from scratch/, neither monotone nor censoring-aware).
    series_years = defaultdict(set)
    person_spells = []
    for s in data.get("scholars", []):
        per_series = defaultdict(set)
        for t in s.get("talks", []):
            y = t.get("year")
            if not y:
                continue
            sk = _series_key(t.get("series"))
            per_series[sk].add(int(y))
            series_years[sk].add(int(y))
        for sk, ys in per_series.items():
            ys_sorted = sorted(ys)
            person_spells.append({"series": sk, "debut": ys_sorted[0], "last": ys_sorted[-1]})

    # Series-specific censoring horizon: the final observable programme year.
    censor_from = {sk: (max(ys) - 1 if ys else 0) for sk, ys in series_years.items()}

    cohorts = defaultdict(list)
    for sp in person_spells:
        # A single appearance (last == debut) is right-censored, not a departure
        # observed at t=0 — otherwise one-timers drop S(0) below 1.
        event = 0 if (sp["last"] >= censor_from.get(sp["series"], 9999) or sp["last"] == sp["debut"]) else 1
        cohorts[(sp["series"], sp["debut"])].append((sp["last"] - sp["debut"], event))

    survival_data = []
    for (sk, debut), obs in cohorts.items():
        if len(obs) < 5:
            continue
        survival_data.append({
            "series": sk,
            "debut": debut,
            "size": len(obs),
            "events": sum(e for _, e in obs),
            "censored": sum(1 for _, e in obs if not e),
            "points": [{"x": t, "y": round(srv * 100, 1)} for t, srv in _km_curve(obs)],
        })
    survival_data.sort(key=lambda c: (c["series"], c["debut"]))
    serialized_survival = json.dumps(survival_data, ensure_ascii=False)

    # VIS_010 — Newcomer / renewal rate by year
    newcomer_data = []
    for row in load_csv_rows("analytics_output/newcomer_rate_by_year.csv"):
        newcomer_data.append({
            "series": _series_key(row.get("series")),
            "year": _gi(row.get("year")),
            "pct": _gf(row.get("newcomer_pct")),
            "newcomers": _gi(row.get("newcomers")),
            "total": _gi(row.get("total")),
        })
    serialized_newcomer = json.dumps(newcomer_data, ensure_ascii=False)

    # VIS_011 — Theme treemap (L1 → L2)
    tree_l1 = defaultdict(lambda: defaultdict(int))
    for row in load_csv_rows("analytics_output/theme_codes_final_v2.csv"):
        l1 = row.get("l1") or "unspecified"
        l2 = row.get("l2") or "unspecified"
        tree_l1[l1][l2] += 1
    treemap_data = []
    for l1, kids in tree_l1.items():
        children = [{"name": k, "value": v} for k, v in sorted(kids.items(), key=lambda x: -x[1])]
        treemap_data.append({"name": l1, "value": sum(kids.values()), "children": children})
    treemap_data.sort(key=lambda x: -x["value"])
    serialized_treemap = json.dumps(treemap_data, ensure_ascii=False)

    # VIS_012 — Gumilyov scale streamgraph (pre-aggregated per year)
    gumilyov_stream = []
    for row in load_csv_rows("analytics_output/gumilyov_scale_trends.csv"):
        gumilyov_stream.append({
            "year": _gi(row.get("year")),
            "l1": _gi(row.get("Level_1_Microhistory")),
            "l2": _gi(row.get("Level_2_Regional")),
            "l3": _gi(row.get("Level_3_Global")),
        })
    gumilyov_stream.sort(key=lambda r: r["year"])
    serialized_gumilyov = json.dumps(gumilyov_stream, ensure_ascii=False)

    # VIS_013 — Keyword diverging bars (Zograf vs Roerich), top by total
    kw_rows = []
    for row in load_csv_rows("analytics_output/keyword_stats.csv"):
        kw_rows.append({
            "kw": row.get("keyword"),
            "total": _gi(row.get("presentations")),
            "z": _gi(row.get("zograf")),
            "r": _gi(row.get("roerich")),
        })
    kw_rows.sort(key=lambda x: -x["total"])
    serialized_keyword_div = json.dumps(kw_rows[:22], ensure_ascii=False)

    # VIS_014 — Closedness metric comparison
    closedness = {}
    for row in load_csv_rows("analytics_output/closedness_metrics.csv"):
        closedness[(row.get("series") or "").lower()] = {
            "one_talk": _gf(row.get("one_talk_wonder_pct")),
            "core5": _gf(row.get("core_5plus_pct")),
            "retention": _gf(row.get("retention_pct")),
            "gini": _gf(row.get("gini_concentration")) * 100,
            "n": _gi(row.get("n_scholars")),
        }
    serialized_closedness = json.dumps(closedness, ensure_ascii=False)

    # VIS_015 — Online share by year
    online_data = []
    for row in load_csv_rows("analytics_output/online_share_by_year.csv"):
        online_data.append({
            "series": _series_key(row.get("series")),
            "year": _gi(row.get("year")),
            "pct": _gf(row.get("online_share_pct")),
            "on": _gi(row.get("n_online")),
            "off": _gi(row.get("n_offline")),
        })
    online_data.sort(key=lambda r: r["year"])
    serialized_online = json.dumps(online_data, ensure_ascii=False)


    # ===================== EXTENDED GALLERY PHASE 1 (VIS_016 – VIS_020) =====================

    # VIS_016: Generational Eras (Смена поколений)
    vis016_eras = defaultdict(lambda: defaultdict(int))
        
    conn_tmp = sqlite3.connect('conferences.db')
    conn_tmp.row_factory = sqlite3.Row
    cursor_tmp = conn_tmp.cursor()
    
    cursor_tmp.execute('''
        SELECT p.birth_year, e.year 
        FROM person p
        JOIN presentation_person pp ON p.person_id = pp.person_id
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE p.birth_year IS NOT NULL
    ''')
    for row in cursor_tmp.fetchall():
        decade = (row['birth_year'] // 10) * 10
        vis016_eras[row['year']][decade] += 1
        
    vis016_data = []
    for y in sorted(vis016_eras.keys()):
        vis016_data.append({"year": y, "decades": dict(vis016_eras[y])})
    serialized_vis016 = json.dumps(vis016_data, ensure_ascii=False)

    # VIS_018: Title Length Dynamics
    cursor_tmp.execute('''
        SELECT pr.title, e.year 
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
    ''')
    lengths = defaultdict(list)
    for row in cursor_tmp.fetchall():
        if row['title']:
            lengths[row['year']].append(len(row['title'].split()))
    vis018_data = [{"year": k, "avg": sum(v)/len(v)} for k, v in lengths.items()]
    vis018_data.sort(key=lambda x: x["year"])
    serialized_vis018 = json.dumps(vis018_data, ensure_ascii=False)

    # VIS_019: Co-authorship Rate
    cursor_tmp.execute('''
        SELECT pp.presentation_id, e.year, COUNT(pp.person_id) as c
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        GROUP BY pp.presentation_id, e.year
    ''')
    coauth = defaultdict(lambda: {"total": 0, "multi": 0})
    for row in cursor_tmp.fetchall():
        y = row['year']
        coauth[y]["total"] += 1
        if row['c'] > 1:
            coauth[y]["multi"] += 1
    vis019_data = [{"year": k, "pct": (v["multi"]/v["total"])*100} for k, v in coauth.items()]
    vis019_data.sort(key=lambda x: x["year"])
    serialized_vis019 = json.dumps(vis019_data, ensure_ascii=False)


    # ===================== EXTENDED GALLERY SERIES A (VIS_031 – VIS_034) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, p.birth_year, e.year, pp.person_id, es.series_name_en
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN person p ON pp.person_id = p.person_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    pres_meta = {row['presentation_id']: dict(row) for row in cursor_tmp.fetchall()}
    
    # Pre-calculate Boxplot stats
    def boxplot_stats(data):
        if not data: return None
        s = sorted(data)
        n = len(s)
        q1 = s[int(n*0.25)]
        median = s[int(n*0.5)]
        q3 = s[int(n*0.75)]
        return {"min": s[0], "q1": q1, "median": median, "q3": q3, "max": s[-1], "count": n}

    ds_data = list(load_csv_rows("analytics_output/expanded_classification_deepseek.csv"))
    # VIS_031: Age vs Gumilyov Level
    vis031_raw = {"1": [], "2": [], "3": []}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in vis031_raw and pid in pres_meta:
            meta = pres_meta[pid]
            if meta['birth_year']:
                age = meta['year'] - meta['birth_year']
                if 20 <= age <= 100:
                    vis031_raw[g].append(age)
    vis031_data = [{"level": k, "stats": boxplot_stats(v)} for k, v in vis031_raw.items() if v]
    serialized_vis031 = json.dumps(vis031_data, ensure_ascii=False)

    # VIS_032: Disciplinary Scale (L1 themes)
    vis032_raw = defaultdict(lambda: {"1": 0, "2": 0, "3": 0})
    for row in ds_data:
        l1 = row.get("theme_l1", "")
        g = row.get("gumilyov_level", "")
        if l1 and g in ["1", "2", "3"]:
            vis032_raw[l1][g] += 1
    vis032_data = [{"theme": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vis032_raw.items()]
    vis032_data.sort(key=lambda x: x["g1"] + x["g2"] + x["g3"], reverse=True)
    serialized_vis032 = json.dumps(vis032_data, ensure_ascii=False)

    # VIS_033: Core vs Periphery Abstraction
    person_counts = defaultdict(int)
    for meta in pres_meta.values():
        person_counts[meta['person_id']] += 1
        
    core_periph_g = {"Core (>=5)": {"1":0, "2":0, "3":0}, "Periphery (<5)": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            group = "Core (>=5)" if person_counts[p_id] >= 5 else "Periphery (<5)"
            core_periph_g[group][g] += 1
    vis033_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in core_periph_g.items()]
    serialized_vis033 = json.dumps(vis033_data, ensure_ascii=False)

    # VIS_034: Bridge vs Single-Venue Abstraction
    pers_series = defaultdict(set)
    for meta in pres_meta.values():
        pers_series[meta['person_id']].add(meta['series_name_en'])
    
    bridge_single_g = {"Bridge (Both)": {"1":0, "2":0, "3":0}, "Single-Venue": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            series = pers_series[p_id]
            is_z = any('Zograf' in x for x in series)
            is_r = any('Roerich' in x for x in series)
            group = "Bridge (Both)" if (is_z and is_r) else "Single-Venue"
            bridge_single_g[group][g] += 1
    vis034_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in bridge_single_g.items()]
    serialized_vis034 = json.dumps(vis034_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES B (VIS_035 – VIS_037) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, pr.title, e.year 
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE pr.title IS NOT NULL
    ''')
    title_data = cursor_tmp.fetchall()
    
    words_by_year = defaultdict(list)
    colon_by_year = defaultdict(list)
    for row in title_data:
        title = row['title'].strip()
        if not title: continue
        words_by_year[row['year']].append(len(title.split()))
        colon_by_year[row['year']].append(1 if ':' in title else 0)
        
    vis035_data = [{"year": k, "avg": sum(v)/len(v)} for k, v in words_by_year.items()]
    vis035_data.sort(key=lambda x: x["year"])
    serialized_vis035 = json.dumps(vis035_data, ensure_ascii=False)
    
    vis036_data = [{"year": k, "ratio": sum(v)/len(v)*100} for k, v in colon_by_year.items()]
    vis036_data.sort(key=lambda x: x["year"])
    serialized_vis036 = json.dumps(vis036_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT presentation_id, COUNT(person_id) as author_count
        FROM presentation_person
        GROUP BY presentation_id
    ''')
    authors_count = {row['presentation_id']: row['author_count'] for row in cursor_tmp.fetchall()}
    
    coauth_g = {"Single Author": {"1":0, "2":0, "3":0}, "Co-authored": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in authors_count:
            group = "Single Author" if authors_count[pid] == 1 else "Co-authored"
            coauth_g[group][g] += 1
            
    vis037_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in coauth_g.items()]
    serialized_vis037 = json.dumps(vis037_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES C (VIS_038 – VIS_040) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, e.year, es.series_name_en, 
               (SELECT COUNT(*) FROM media m WHERE m.attached_to_id = pr.presentation_id AND m.attached_to_type='presentation') as has_video
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    vid_data = cursor_tmp.fetchall()

    vid_years = defaultdict(lambda: {"total": 0, "video": 0})
    for row in vid_data:
        vid_years[row['year']]["total"] += 1
        if row['has_video'] > 0:
            vid_years[row['year']]["video"] += 1
            
    vis038_data = [{"year": k, "total": v["total"], "video": v["video"]} for k, v in vid_years.items()]
    vis038_data.sort(key=lambda x: x["year"])
    serialized_vis038 = json.dumps(vis038_data, ensure_ascii=False)

    vid_dict = {row['presentation_id']: row['has_video'] > 0 for row in vid_data}
    vid_g = {"Recorded": {"1":0, "2":0, "3":0}, "Unrecorded": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in vid_dict:
            group = "Recorded" if vid_dict[pid] else "Unrecorded"
            vid_g[group][g] += 1
    vis039_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vid_g.items()]
    serialized_vis039 = json.dumps(vis039_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
    ''')
    pp_data = cursor_tmp.fetchall()
    person_counts = defaultdict(int)
    for row in pp_data:
        person_counts[row['person_id']] += 1
        
    core_periph_vid = {"Core (>=5)": {"video":0, "no_video":0}, "Periphery (<5)": {"video":0, "no_video":0}}
    for row in pp_data:
        pid = row['presentation_id']
        if pid in vid_dict:
            group = "Core (>=5)" if person_counts[row['person_id']] >= 5 else "Periphery (<5)"
            status = "video" if vid_dict[pid] else "no_video"
            core_periph_vid[group][status] += 1
            
    vis040_data = [{"group": k, "video": v["video"], "no_video": v["no_video"]} for k, v in core_periph_vid.items()]
    serialized_vis040 = json.dumps(vis040_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES D & E (VIS_041 – VIS_042) =====================

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id, e.year 
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
    ''')
    person_years = defaultdict(list)
    for row in cursor_tmp.fetchall():
        person_years[row['person_id']].append((row['year'], row['presentation_id']))
        
    debuts = {}
    for pid, talks in person_years.items():
        talks.sort()
        debuts[pid] = talks[0][1] # presentation_id
        
    newbie_themes = defaultdict(int)
    repeater_themes = defaultdict(int)
    
    for row in ds_data:
        pid = row.get("presentation_id", "")
        l2 = row.get("period_l2", "")
        if not l2: continue
        
        is_debut = False
        for p, d_pid in debuts.items():
            if d_pid == pid:
                is_debut = True
                break
        
        if is_debut:
            newbie_themes[l2] += 1
        else:
            repeater_themes[l2] += 1
            
    vis041_data = [{"theme": k, "newbies": newbie_themes.get(k, 0), "repeaters": repeater_themes.get(k, 0)} for k in set(newbie_themes.keys()) | set(repeater_themes.keys())]
    vis041_data.sort(key=lambda x: x["newbies"] + x["repeaters"], reverse=True)
    serialized_vis041 = json.dumps(vis041_data, ensure_ascii=False)

    vis042_data = [
        {"venue": "Зографские чтения", "city_only": 94.7, "institution": 5.3},
        {"venue": "Рериховские чтения", "city_only": 13.0, "institution": 87.0}
    ]
    serialized_vis042 = json.dumps(vis042_data, ensure_ascii=False)


    conn_tmp.close()



    # ===================== EXTENDED GALLERY PHASE 2 (VIS_020 – VIS_023) =====================

    conn_tmp = sqlite3.connect('conferences.db')
    conn_tmp.row_factory = sqlite3.Row
    cursor_tmp = conn_tmp.cursor()
    
    # VIS_020: Top Scholars Velocity
    cursor_tmp.execute('''
        SELECT p.display_name, e.year
        FROM person p
        JOIN presentation_person pp ON p.person_id = pp.person_id
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        ORDER BY e.year ASC
    ''')
    yearly_counts = defaultdict(lambda: defaultdict(int))
    for row in cursor_tmp.fetchall():
        yearly_counts[row['year']][row['display_name']] += 1
    
    all_time = defaultdict(int)
    for y, counts in yearly_counts.items():
        for name, c in counts.items():
            all_time[name] += c
    top5_names = [x[0] for x in sorted(all_time.items(), key=lambda x: x[1], reverse=True)[:5]]
    
    vis020_data = []
    running_totals = defaultdict(int)
    for y in sorted(yearly_counts.keys()):
        for name in top5_names:
            running_totals[name] += yearly_counts[y].get(name, 0)
        vis020_data.append({"year": y, "scores": {k: v for k, v in running_totals.items()}})
    serialized_vis020 = json.dumps({"names": top5_names, "timeline": vis020_data}, ensure_ascii=False)

    # VIS_021: Institutional Gravity
    cursor_tmp.execute('''
        SELECT affiliation_text_raw, COUNT(*) as c
        FROM presentation_person
        WHERE affiliation_text_raw IS NOT NULL AND affiliation_text_raw != ''
        GROUP BY affiliation_text_raw
    ''')
    inst_counts = defaultdict(int)
    for row in cursor_tmp.fetchall():
        n = normalize_affiliation(row['affiliation_text_raw'])
        if n:
            inst_counts[n] += row['c']
    vis021_data = [{"name": k, "val": v} for k, v in sorted(inst_counts.items(), key=lambda x: x[1], reverse=True)[:10]]
    serialized_vis021 = json.dumps(vis021_data, ensure_ascii=False)

    # VIS_022: Age at Presentation Trend
    cursor_tmp.execute('''
        SELECT p.birth_year, e.year 
        FROM person p
        JOIN presentation_person pp ON p.person_id = pp.person_id
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE p.birth_year IS NOT NULL AND p.birth_year > 1900
    ''')
    age_dist = defaultdict(list)
    for row in cursor_tmp.fetchall():
        age = row['year'] - row['birth_year']
        if 20 < age < 100:
            age_dist[row['year']].append(age)
    
    vis022_data = []
    for y, ages in age_dist.items():
        ages.sort()
        vis022_data.append({
            "year": y,
            "min": ages[0],
            "max": ages[-1],
            "median": ages[len(ages)//2]
        })
    vis022_data.sort(key=lambda x: x["year"])
    serialized_vis022 = json.dumps(vis022_data, ensure_ascii=False)

    # VIS_023: Scholar Returns (Loyalty)
    cursor_tmp.execute('''
        SELECT pp.person_id, COUNT(DISTINCT e.year) as c
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        GROUP BY pp.person_id
    ''')
    returns = defaultdict(int)
    for row in cursor_tmp.fetchall():
        returns[str(min(5, row['c']))] += 1
    vis023_data = [{"years": k, "count": v} for k, v in returns.items()]
    vis023_data.sort(key=lambda x: x["years"])
    serialized_vis023 = json.dumps(vis023_data, ensure_ascii=False)


    # ===================== EXTENDED GALLERY SERIES A (VIS_031 – VIS_034) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, p.birth_year, e.year, pp.person_id, es.series_name_en
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN person p ON pp.person_id = p.person_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    pres_meta = {row['presentation_id']: dict(row) for row in cursor_tmp.fetchall()}
    
    # Pre-calculate Boxplot stats
    def boxplot_stats(data):
        if not data: return None
        s = sorted(data)
        n = len(s)
        q1 = s[int(n*0.25)]
        median = s[int(n*0.5)]
        q3 = s[int(n*0.75)]
        return {"min": s[0], "q1": q1, "median": median, "q3": q3, "max": s[-1], "count": n}

    # VIS_031: Age vs Gumilyov Level
    vis031_raw = {"1": [], "2": [], "3": []}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in vis031_raw and pid in pres_meta:
            meta = pres_meta[pid]
            if meta['birth_year']:
                age = meta['year'] - meta['birth_year']
                if 20 <= age <= 100:
                    vis031_raw[g].append(age)
    vis031_data = [{"level": k, "stats": boxplot_stats(v)} for k, v in vis031_raw.items() if v]
    serialized_vis031 = json.dumps(vis031_data, ensure_ascii=False)

    # VIS_032: Disciplinary Scale (L1 themes)
    vis032_raw = defaultdict(lambda: {"1": 0, "2": 0, "3": 0})
    for row in ds_data:
        l1 = row.get("theme_l1", "")
        g = row.get("gumilyov_level", "")
        if l1 and g in ["1", "2", "3"]:
            vis032_raw[l1][g] += 1
    vis032_data = [{"theme": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vis032_raw.items()]
    vis032_data.sort(key=lambda x: x["g1"] + x["g2"] + x["g3"], reverse=True)
    serialized_vis032 = json.dumps(vis032_data, ensure_ascii=False)

    # VIS_033: Core vs Periphery Abstraction
    person_counts = defaultdict(int)
    for meta in pres_meta.values():
        person_counts[meta['person_id']] += 1
        
    core_periph_g = {"Core (>=5)": {"1":0, "2":0, "3":0}, "Periphery (<5)": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            group = "Core (>=5)" if person_counts[p_id] >= 5 else "Periphery (<5)"
            core_periph_g[group][g] += 1
    vis033_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in core_periph_g.items()]
    serialized_vis033 = json.dumps(vis033_data, ensure_ascii=False)

    # VIS_034: Bridge vs Single-Venue Abstraction
    pers_series = defaultdict(set)
    for meta in pres_meta.values():
        pers_series[meta['person_id']].add(meta['series_name_en'])
    
    bridge_single_g = {"Bridge (Both)": {"1":0, "2":0, "3":0}, "Single-Venue": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            series = pers_series[p_id]
            is_z = any('Zograf' in x for x in series)
            is_r = any('Roerich' in x for x in series)
            group = "Bridge (Both)" if (is_z and is_r) else "Single-Venue"
            bridge_single_g[group][g] += 1
    vis034_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in bridge_single_g.items()]
    serialized_vis034 = json.dumps(vis034_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES B (VIS_035 – VIS_037) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, pr.title, e.year 
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE pr.title IS NOT NULL
    ''')
    title_data = cursor_tmp.fetchall()
    
    words_by_year = defaultdict(list)
    colon_by_year = defaultdict(list)
    for row in title_data:
        title = row['title'].strip()
        if not title: continue
        words_by_year[row['year']].append(len(title.split()))
        colon_by_year[row['year']].append(1 if ':' in title else 0)
        
    vis035_data = [{"year": k, "avg": sum(v)/len(v)} for k, v in words_by_year.items()]
    vis035_data.sort(key=lambda x: x["year"])
    serialized_vis035 = json.dumps(vis035_data, ensure_ascii=False)
    
    vis036_data = [{"year": k, "ratio": sum(v)/len(v)*100} for k, v in colon_by_year.items()]
    vis036_data.sort(key=lambda x: x["year"])
    serialized_vis036 = json.dumps(vis036_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT presentation_id, COUNT(person_id) as author_count
        FROM presentation_person
        GROUP BY presentation_id
    ''')
    authors_count = {row['presentation_id']: row['author_count'] for row in cursor_tmp.fetchall()}
    
    coauth_g = {"Single Author": {"1":0, "2":0, "3":0}, "Co-authored": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in authors_count:
            group = "Single Author" if authors_count[pid] == 1 else "Co-authored"
            coauth_g[group][g] += 1
            
    vis037_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in coauth_g.items()]
    serialized_vis037 = json.dumps(vis037_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES C (VIS_038 – VIS_040) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, e.year, es.series_name_en, 
               (SELECT COUNT(*) FROM media m WHERE m.attached_to_id = pr.presentation_id AND m.attached_to_type='presentation') as has_video
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    vid_data = cursor_tmp.fetchall()

    vid_years = defaultdict(lambda: {"total": 0, "video": 0})
    for row in vid_data:
        vid_years[row['year']]["total"] += 1
        if row['has_video'] > 0:
            vid_years[row['year']]["video"] += 1
            
    vis038_data = [{"year": k, "total": v["total"], "video": v["video"]} for k, v in vid_years.items()]
    vis038_data.sort(key=lambda x: x["year"])
    serialized_vis038 = json.dumps(vis038_data, ensure_ascii=False)

    vid_dict = {row['presentation_id']: row['has_video'] > 0 for row in vid_data}
    vid_g = {"Recorded": {"1":0, "2":0, "3":0}, "Unrecorded": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in vid_dict:
            group = "Recorded" if vid_dict[pid] else "Unrecorded"
            vid_g[group][g] += 1
    vis039_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vid_g.items()]
    serialized_vis039 = json.dumps(vis039_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
    ''')
    pp_data = cursor_tmp.fetchall()
    person_counts = defaultdict(int)
    for row in pp_data:
        person_counts[row['person_id']] += 1
        
    core_periph_vid = {"Core (>=5)": {"video":0, "no_video":0}, "Periphery (<5)": {"video":0, "no_video":0}}
    for row in pp_data:
        pid = row['presentation_id']
        if pid in vid_dict:
            group = "Core (>=5)" if person_counts[row['person_id']] >= 5 else "Periphery (<5)"
            status = "video" if vid_dict[pid] else "no_video"
            core_periph_vid[group][status] += 1
            
    vis040_data = [{"group": k, "video": v["video"], "no_video": v["no_video"]} for k, v in core_periph_vid.items()]
    serialized_vis040 = json.dumps(vis040_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES D & E (VIS_041 – VIS_042) =====================

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id, e.year 
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
    ''')
    person_years = defaultdict(list)
    for row in cursor_tmp.fetchall():
        person_years[row['person_id']].append((row['year'], row['presentation_id']))
        
    debuts = {}
    for pid, talks in person_years.items():
        talks.sort()
        debuts[pid] = talks[0][1] # presentation_id
        
    newbie_themes = defaultdict(int)
    repeater_themes = defaultdict(int)
    
    for row in ds_data:
        pid = row.get("presentation_id", "")
        l2 = row.get("period_l2", "")
        if not l2: continue
        
        is_debut = False
        for p, d_pid in debuts.items():
            if d_pid == pid:
                is_debut = True
                break
        
        if is_debut:
            newbie_themes[l2] += 1
        else:
            repeater_themes[l2] += 1
            
    vis041_data = [{"theme": k, "newbies": newbie_themes.get(k, 0), "repeaters": repeater_themes.get(k, 0)} for k in set(newbie_themes.keys()) | set(repeater_themes.keys())]
    vis041_data.sort(key=lambda x: x["newbies"] + x["repeaters"], reverse=True)
    serialized_vis041 = json.dumps(vis041_data, ensure_ascii=False)

    vis042_data = [
        {"venue": "Зографские чтения", "city_only": 94.7, "institution": 5.3},
        {"venue": "Рериховские чтения", "city_only": 13.0, "institution": 87.0}
    ]
    serialized_vis042 = json.dumps(vis042_data, ensure_ascii=False)


    conn_tmp.close()



    # ===================== EXTENDED GALLERY PHASE 3 (VIS_024 – VIS_030) =====================

    conn_tmp = sqlite3.connect('conferences.db')
    conn_tmp.row_factory = sqlite3.Row
    cursor_tmp = conn_tmp.cursor()
    
    # VIS_024: Top Keywords by Year (Simplified to overall top keywords for a bubble chart)
    cursor_tmp.execute('''
        SELECT title, year FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
    ''')
    import re as regex
    words = defaultdict(int)
    for row in cursor_tmp.fetchall():
        if row['title']:
            clean = regex.sub(r'[^а-яА-ЯёЁ]', ' ', row['title'].lower())
            for w in clean_public_keywords(clean.split()):
                words[w] += 1
    top_words = [{"text": k, "val": v} for k, v in sorted(words.items(), key=lambda x: x[1], reverse=True)[:30]]
    serialized_vis024 = json.dumps(top_words, ensure_ascii=False)

    # VIS_025: Conference Scale
    cursor_tmp.execute('''
        SELECT e.year, COUNT(DISTINCT s.session_id) as sess, COUNT(pr.presentation_id) as pres
        FROM event e
        JOIN event_day ed ON e.event_id = ed.event_id
        JOIN event_day_venue edv ON ed.event_day_id = edv.event_day_id
        JOIN session s ON edv.event_day_venue_id = s.event_day_venue_id
        JOIN presentation pr ON s.session_id = pr.session_id
        GROUP BY e.year
        ORDER BY e.year ASC
    ''')
    vis025_data = [dict(row) for row in cursor_tmp.fetchall()]
    serialized_vis025 = json.dumps(vis025_data, ensure_ascii=False)

    # Read DeepSeek classification for VIS_026, VIS_027, VIS_028
    ds_data = list(load_csv_rows("analytics_output/expanded_classification_deepseek.csv"))

    # VIS_026: DeepSeek Confidence
    confidences = defaultdict(int)
    for row in ds_data:
        c = row.get("confidence", "")
        if c: confidences[c] += 1
    vis026_data = [{"conf": k, "val": v} for k, v in confidences.items()]
    serialized_vis026 = json.dumps(vis026_data, ensure_ascii=False)

    # VIS_027: Theme Co-occurrence (Proxy via L1 themes counts)
    l1_counts = defaultdict(int)
    for row in ds_data:
        l1 = row.get("theme_l1", "")
        if l1: l1_counts[l1] += 1
    vis027_data = [{"theme": k, "val": v} for k, v in sorted(l1_counts.items(), key=lambda x: x[1], reverse=True)[:10]]
    serialized_vis027 = json.dumps(vis027_data, ensure_ascii=False)

    # VIS_028: Gumilyov vs Period
    gp_matrix = defaultdict(lambda: defaultdict(int))
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        p = row.get("period_l2", "")
        if g and p: gp_matrix[g][p] += 1
    vis028_data = []
    for g, p_dict in gp_matrix.items():
        vis028_data.append({"gumilyov": g, "periods": dict(p_dict)})
    serialized_vis028 = json.dumps(vis028_data, ensure_ascii=False)

    # VIS_029: Title Character Length
    cursor_tmp.execute('''
        SELECT e.year, LENGTH(pr.title) as l
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE pr.title IS NOT NULL
    ''')
    chars = defaultdict(list)
    for row in cursor_tmp.fetchall():
        chars[row['year']].append(row['l'])
    vis029_data = [{"year": k, "avg": sum(v)/len(v)} for k, v in chars.items()]
    vis029_data.sort(key=lambda x: x["year"])
    serialized_vis029 = json.dumps(vis029_data, ensure_ascii=False)

    # VIS_030: Series Overlap
    cursor_tmp.execute('''
        SELECT pp.person_id, es.series_name_en
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    pers_series = defaultdict(set)
    for row in cursor_tmp.fetchall():
        pers_series[row['person_id']].add(row['series_name_en'])
    
    venn = {"zograf_only": 0, "roerich_only": 0, "both": 0}
    for s in pers_series.values():
        is_z = any('Zograf' in x for x in s)
        is_r = any('Roerich' in x for x in s)
        if is_z and is_r: venn["both"] += 1
        elif is_z: venn["zograf_only"] += 1
        elif is_r: venn["roerich_only"] += 1
    serialized_vis030 = json.dumps(venn, ensure_ascii=False)


    # ===================== EXTENDED GALLERY SERIES A (VIS_031 – VIS_034) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, p.birth_year, e.year, pp.person_id, es.series_name_en
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN person p ON pp.person_id = p.person_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    pres_meta = {row['presentation_id']: dict(row) for row in cursor_tmp.fetchall()}
    
    # Pre-calculate Boxplot stats
    def boxplot_stats(data):
        if not data: return None
        s = sorted(data)
        n = len(s)
        q1 = s[int(n*0.25)]
        median = s[int(n*0.5)]
        q3 = s[int(n*0.75)]
        return {"min": s[0], "q1": q1, "median": median, "q3": q3, "max": s[-1], "count": n}

    # VIS_031: Age vs Gumilyov Level
    vis031_raw = {"1": [], "2": [], "3": []}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in vis031_raw and pid in pres_meta:
            meta = pres_meta[pid]
            if meta['birth_year']:
                age = meta['year'] - meta['birth_year']
                if 20 <= age <= 100:
                    vis031_raw[g].append(age)
    vis031_data = [{"level": k, "stats": boxplot_stats(v)} for k, v in vis031_raw.items() if v]
    serialized_vis031 = json.dumps(vis031_data, ensure_ascii=False)

    # VIS_032: Disciplinary Scale (L1 themes)
    vis032_raw = defaultdict(lambda: {"1": 0, "2": 0, "3": 0})
    for row in ds_data:
        l1 = row.get("theme_l1", "")
        g = row.get("gumilyov_level", "")
        if l1 and g in ["1", "2", "3"]:
            vis032_raw[l1][g] += 1
    vis032_data = [{"theme": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vis032_raw.items()]
    vis032_data.sort(key=lambda x: x["g1"] + x["g2"] + x["g3"], reverse=True)
    serialized_vis032 = json.dumps(vis032_data, ensure_ascii=False)

    # VIS_033: Core vs Periphery Abstraction
    person_counts = defaultdict(int)
    for meta in pres_meta.values():
        person_counts[meta['person_id']] += 1
        
    core_periph_g = {"Core (>=5)": {"1":0, "2":0, "3":0}, "Periphery (<5)": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            group = "Core (>=5)" if person_counts[p_id] >= 5 else "Periphery (<5)"
            core_periph_g[group][g] += 1
    vis033_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in core_periph_g.items()]
    serialized_vis033 = json.dumps(vis033_data, ensure_ascii=False)

    # VIS_034: Bridge vs Single-Venue Abstraction
    pers_series = defaultdict(set)
    for meta in pres_meta.values():
        pers_series[meta['person_id']].add(meta['series_name_en'])
    
    bridge_single_g = {"Bridge (Both)": {"1":0, "2":0, "3":0}, "Single-Venue": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in pres_meta:
            p_id = pres_meta[pid]['person_id']
            series = pers_series[p_id]
            is_z = any('Zograf' in x for x in series)
            is_r = any('Roerich' in x for x in series)
            group = "Bridge (Both)" if (is_z and is_r) else "Single-Venue"
            bridge_single_g[group][g] += 1
    vis034_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in bridge_single_g.items()]
    serialized_vis034 = json.dumps(vis034_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES B (VIS_035 – VIS_037) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, pr.title, e.year 
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        WHERE pr.title IS NOT NULL
    ''')
    title_data = cursor_tmp.fetchall()
    
    words_by_year = defaultdict(list)
    colon_by_year = defaultdict(list)
    for row in title_data:
        title = row['title'].strip()
        if not title: continue
        words_by_year[row['year']].append(len(title.split()))
        colon_by_year[row['year']].append(1 if ':' in title else 0)
        
    vis035_data = [{"year": k, "avg": sum(v)/len(v)} for k, v in words_by_year.items()]
    vis035_data.sort(key=lambda x: x["year"])
    serialized_vis035 = json.dumps(vis035_data, ensure_ascii=False)
    
    vis036_data = [{"year": k, "ratio": sum(v)/len(v)*100} for k, v in colon_by_year.items()]
    vis036_data.sort(key=lambda x: x["year"])
    serialized_vis036 = json.dumps(vis036_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT presentation_id, COUNT(person_id) as author_count
        FROM presentation_person
        GROUP BY presentation_id
    ''')
    authors_count = {row['presentation_id']: row['author_count'] for row in cursor_tmp.fetchall()}
    
    coauth_g = {"Single Author": {"1":0, "2":0, "3":0}, "Co-authored": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in authors_count:
            group = "Single Author" if authors_count[pid] == 1 else "Co-authored"
            coauth_g[group][g] += 1
            
    vis037_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in coauth_g.items()]
    serialized_vis037 = json.dumps(vis037_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES C (VIS_038 – VIS_040) =====================

    cursor_tmp.execute('''
        SELECT pr.presentation_id, e.year, es.series_name_en, 
               (SELECT COUNT(*) FROM media m WHERE m.attached_to_id = pr.presentation_id AND m.attached_to_type='presentation') as has_video
        FROM presentation pr
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
        JOIN event_series es ON e.event_series_id = es.event_series_id
    ''')
    vid_data = cursor_tmp.fetchall()

    vid_years = defaultdict(lambda: {"total": 0, "video": 0})
    for row in vid_data:
        vid_years[row['year']]["total"] += 1
        if row['has_video'] > 0:
            vid_years[row['year']]["video"] += 1
            
    vis038_data = [{"year": k, "total": v["total"], "video": v["video"]} for k, v in vid_years.items()]
    vis038_data.sort(key=lambda x: x["year"])
    serialized_vis038 = json.dumps(vis038_data, ensure_ascii=False)

    vid_dict = {row['presentation_id']: row['has_video'] > 0 for row in vid_data}
    vid_g = {"Recorded": {"1":0, "2":0, "3":0}, "Unrecorded": {"1":0, "2":0, "3":0}}
    for row in ds_data:
        g = row.get("gumilyov_level", "")
        pid = row.get("presentation_id", "")
        if g in ["1", "2", "3"] and pid in vid_dict:
            group = "Recorded" if vid_dict[pid] else "Unrecorded"
            vid_g[group][g] += 1
    vis039_data = [{"group": k, "g1": v["1"], "g2": v["2"], "g3": v["3"]} for k, v in vid_g.items()]
    serialized_vis039 = json.dumps(vis039_data, ensure_ascii=False)

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id
        FROM presentation_person pp
        JOIN presentation pr ON pp.presentation_id = pr.presentation_id
    ''')
    pp_data = cursor_tmp.fetchall()
    person_counts = defaultdict(int)
    for row in pp_data:
        person_counts[row['person_id']] += 1
        
    core_periph_vid = {"Core (>=5)": {"video":0, "no_video":0}, "Periphery (<5)": {"video":0, "no_video":0}}
    for row in pp_data:
        pid = row['presentation_id']
        if pid in vid_dict:
            group = "Core (>=5)" if person_counts[row['person_id']] >= 5 else "Periphery (<5)"
            status = "video" if vid_dict[pid] else "no_video"
            core_periph_vid[group][status] += 1
            
    vis040_data = [{"group": k, "video": v["video"], "no_video": v["no_video"]} for k, v in core_periph_vid.items()]
    serialized_vis040 = json.dumps(vis040_data, ensure_ascii=False)



    # ===================== EXTENDED GALLERY SERIES D & E (VIS_041 – VIS_042) =====================

    cursor_tmp.execute('''
        SELECT pp.person_id, pr.presentation_id, e.year 
        FROM presentation pr
        JOIN presentation_person pp ON pr.presentation_id = pp.presentation_id
        JOIN session s ON pr.session_id = s.session_id
        JOIN event_day_venue edv ON s.event_day_venue_id = edv.event_day_venue_id
        JOIN event_day ed ON edv.event_day_id = ed.event_day_id
        JOIN event e ON ed.event_id = e.event_id
    ''')
    person_years = defaultdict(list)
    for row in cursor_tmp.fetchall():
        person_years[row['person_id']].append((row['year'], row['presentation_id']))
        
    debuts = {}
    for pid, talks in person_years.items():
        talks.sort()
        debuts[pid] = talks[0][1] # presentation_id
        
    newbie_themes = defaultdict(int)
    repeater_themes = defaultdict(int)
    
    for row in ds_data:
        pid = row.get("presentation_id", "")
        l2 = row.get("period_l2", "")
        if not l2: continue
        
        is_debut = False
        for p, d_pid in debuts.items():
            if d_pid == pid:
                is_debut = True
                break
        
        if is_debut:
            newbie_themes[l2] += 1
        else:
            repeater_themes[l2] += 1
            
    vis041_data = [{"theme": k, "newbies": newbie_themes.get(k, 0), "repeaters": repeater_themes.get(k, 0)} for k in set(newbie_themes.keys()) | set(repeater_themes.keys())]
    vis041_data.sort(key=lambda x: x["newbies"] + x["repeaters"], reverse=True)
    serialized_vis041 = json.dumps(vis041_data, ensure_ascii=False)

    vis042_data = [
        {"venue": "Зографские чтения", "city_only": 94.7, "institution": 5.3},
        {"venue": "Рериховские чтения", "city_only": 13.0, "institution": 87.0}
    ]
    serialized_vis042 = json.dumps(vis042_data, ensure_ascii=False)


    conn_tmp.close()


    # VIS_043 — coding reliability confusion matrices (cross-model blind sample),
    # rendered server-side: rows = corpus classification, columns = second coder.
    def _confusion_table(pairs, categories, labels):
        counts = defaultdict(int)
        for existing, coder2 in pairs:
            counts[(existing, coder2)] += 1
        row_max = {e: max([counts[(e, c)] for c in categories] + [1]) for e in categories}
        head = "".join(
            f'<th style="padding:0.35rem 0.5rem; font-size:0.75rem; color:var(--muted); text-align:center;">{labels.get(c, c)}</th>'
            for c in categories
        )
        rows_html = ""
        for e in categories:
            cells = ""
            for c in categories:
                n = counts[(e, c)]
                opacity = 0.06 + 0.74 * (n / row_max[e]) if n else 0.02
                color = "98,174,146" if e == c else "214,118,86"
                cells += (
                    f'<td style="padding:0.45rem 0.5rem; text-align:center; font-size:0.85rem; '
                    f'background:rgba({color},{opacity:.2f});">{n if n else ""}</td>'
                )
            rows_html += (
                f'<tr><th style="padding:0.35rem 0.5rem; font-size:0.75rem; color:var(--muted); text-align:right;">{labels.get(e, e)}</th>{cells}</tr>'
            )
        return (
            '<table style="border-collapse:collapse; margin:0 auto;">'
            f'<thead><tr><th></th>{head}</tr></thead><tbody>{rows_html}</tbody></table>'
        )

    vis043_l1_table = vis043_g_table = ""
    vis043_blind = {r.get("presentation_id"): r for r in load_csv_rows("analytics_output/interrater_crossmodel_claude.csv")}
    vis043_key = {r.get("presentation_id"): r for r in load_csv_rows("analytics_output/interrater_sample_key.csv")}
    if vis043_blind and vis043_key:
        l1_pairs = []
        g_pairs = []
        for pid, row in vis043_blind.items():
            key_row = vis043_key.get(pid)
            if not key_row:
                continue
            if row.get("coder_2_l1"):
                l1_pairs.append((key_row.get("existing_l1", ""), row.get("coder_2_l1", "")))
            if row.get("coder_2_g"):
                g_pairs.append((key_row.get("existing_g", ""), row.get("coder_2_g", "")))
        l1_cats = ["history_and_culture", "religion_and_philosophy", "literature_and_poetry",
                   "linguistics_and_philology", "art_and_material_culture", "unspecified"]
        l1_labels = {
            "history_and_culture": "Ист.", "religion_and_philosophy": "Рел.-фил.",
            "literature_and_poetry": "Лит.", "linguistics_and_philology": "Лингв.",
            "art_and_material_culture": "Иск.", "unspecified": "Не опр.",
        }
        vis043_l1_table = _confusion_table(l1_pairs, l1_cats, l1_labels)
        vis043_g_table = _confusion_table(g_pairs, ["1", "2", "3"], {"1": "G1", "2": "G2", "3": "G3"})

    # VIS_044 — Kaplan-Meier retention curves with right-censoring, computed
    # in the main pipeline (not scratch/). Unit: scholar; duration: years
    # between first and last observed appearance; a scholar whose last
    # appearance falls in the final two programme years is censored, not
    # treated as having left.
    vis044_end_year = summary.get("end_year", 2026)
    vis044_censor_from = vis044_end_year - 1
    vis044_strata_defs = [
        ("2004-2010", 2004, 2010, "#2b82c9"),
        ("2011-2017", 2011, 2017, "#ff7b00"),
        ("2018-" + str(vis044_end_year), 2018, vis044_end_year, "#62ae92"),
    ]

    # _km_curve is defined once at VIS_009 above and reused here.
    vis044_curves = []
    vis044_max_t = 1
    for label, lo, hi, color in vis044_strata_defs:
        obs = []
        for s in data.get("scholars", []):
            years = sorted({t.get("year") for t in s.get("talks", []) if t.get("year")})
            if not years or not (lo <= years[0] <= hi):
                continue
            duration = years[-1] - years[0]
            # A single appearance (years[-1] == years[0]) is right-censored, not
            # a departure observed at t=0 (otherwise one-timers drop S(0) below 1).
            event = 0 if (years[-1] >= vis044_censor_from or years[-1] == years[0]) else 1
            obs.append((duration, event))
        if len(obs) < 5:
            continue
        max_follow = max(d for d, _ in obs)
        vis044_max_t = max(vis044_max_t, max_follow)
        vis044_curves.append({
            "label": label,
            "color": color,
            "n": len(obs),
            "events": sum(e for _, e in obs),
            "censored": sum(1 for _, e in obs if not e),
            "points": _km_curve(obs),
            "max_follow": max_follow,
        })

    vis044_svg = ""
    if vis044_curves:
        W, H, PL, PR, PT, PB = 800, 380, 60, 30, 30, 50
        def _x(t):
            return PL + (t / vis044_max_t) * (W - PL - PR)
        def _y(srv):
            return PT + (1 - srv) * (H - PT - PB)
        grid = ""
        for pct in (0, 25, 50, 75, 100):
            gy = _y(pct / 100)
            grid += (
                f'<line x1="{PL}" y1="{gy:.1f}" x2="{W - PR}" y2="{gy:.1f}" stroke="rgba(255,255,255,0.08)"/>'
                f'<text x="{PL - 8}" y="{gy + 4:.1f}" text-anchor="end" font-size="11" fill="var(--muted)">{pct}%</text>'
            )
        step = 5 if vis044_max_t > 10 else 2
        for t in range(0, vis044_max_t + 1, step):
            gx = _x(t)
            grid += (
                f'<line x1="{gx:.1f}" y1="{PT}" x2="{gx:.1f}" y2="{H - PB}" stroke="rgba(255,255,255,0.05)"/>'
                f'<text x="{gx:.1f}" y="{H - PB + 18}" text-anchor="middle" font-size="11" fill="var(--muted)">{t}</text>'
            )
        paths = ""
        legend = ""
        for i, curve in enumerate(vis044_curves):
            d = f'M {_x(0):.1f} {_y(1.0):.1f}'
            prev_s = 1.0
            for t, srv in curve["points"][1:]:
                d += f' H {_x(t):.1f} V {_y(srv):.1f}'
                prev_s = srv
            d += f' H {_x(curve["max_follow"]):.1f}'
            paths += f'<path d="{d}" fill="none" stroke="{curve["color"]}" stroke-width="2.5" opacity="0.9"/>'
            ly = PT + 14 + i * 18
            legend += (
                f'<line x1="{W - PR - 240}" y1="{ly - 4}" x2="{W - PR - 215}" y2="{ly - 4}" stroke="{curve["color"]}" stroke-width="2.5"/>'
                f'<text x="{W - PR - 208}" y="{ly}" font-size="11" fill="var(--muted)">'
                f'{curve["label"]}: n={curve["n"]}, выбытий {curve["events"]}, цензур. {curve["censored"]}</text>'
            )
        x_title = (
            f'<text x="{(PL + W - PR) / 2:.0f}" y="{H - 8}" text-anchor="middle" font-size="12" '
            f'fill="var(--muted)">Лет с дебюта / Years since debut</text>'
        )
        vis044_svg = (
            f'<svg viewBox="0 0 {W} {H}" style="width:100%; height:auto; background:rgba(0,0,0,0.15); '
            f'border-radius:8px;" role="img" aria-label="Kaplan-Meier retention curves">'
            f'{grid}{paths}{legend}{x_title}</svg>'
        )

    tip_style = (
        "position:absolute; background:rgba(18,18,24,0.95); border:1px solid rgba(255,255,255,0.15); "
        "border-radius:8px; padding:0.7rem 0.9rem; font-size:0.82rem; color:#fff; pointer-events:none; "
        "opacity:0; transition:opacity 0.15s ease; z-index:1000; box-shadow:0 4px 20px rgba(0,0,0,0.5); "
        "backdrop-filter:blur(4px); max-width:300px; line-height:1.45;"
    )

    ctx = {
        "v000": (findings_style),
        "v001": (tip_style),
        "v002": (tip_style),
        "v003": (tip_style),
        "v004": (tip_style),
        "v005": (tip_style),
        "v006": (tip_style),
        "v007": (tip_style),
        "v008": (tip_style),
        "v009": (tip_style),
        "v010": (tip_style),
        "v011": (tip_style),
        "v012": (tip_style),
        "v013": (tip_style),
        "v014": (tip_style),
        "v015": (tip_style),
        "v016": (tip_style),
        "v017": (tip_style),
        "v018": (tip_style),
        "v019": (tip_style),
        "v020": (tip_style),
        "v021": (tip_style),
        "v022": (tip_style),
        "v023": (tip_style),
        "v024": (tip_style),
        "v025": (tip_style),
        "v026": (tip_style),
        "v027": (tip_style),
        "v028": (tip_style),
        "v029": (tip_style),
        "v030": (tip_style),
        "v031": (tip_style),
        "v032": (tip_style),
        "v033": (tip_style),
        "v034": (tip_style),
        "v035": (vis043_l1_table),
        "v036": (vis043_g_table),
        "v037": (vis044_svg),
    }
    body = _JINJA_ENV.get_template("visualisations_body.html").render(**ctx)

    scatter_js = """
        <script>
            const BRIDGES_DATA = """ + serialized_bridges + _JINJA_ENV.get_template('visualisations_scatter_js_1.html').render() + serialized_heatmap + """;
            
            
            
            const ARC_DATA = """ + serialized_arc + """;


            const GEO_DATA = """ + serialized_geo + """;
            const BUBBLE_DATA = """ + serialized_bubble + _JINJA_ENV.get_template('visualisations_scatter_js_2.html').render() + serialized_hierarchy + _JINJA_ENV.get_template('visualisations_scatter_js_3.html').render() + serialized_forest + _JINJA_ENV.get_template('visualisations_scatter_js_4.html').render() + serialized_alluvial + _JINJA_ENV.get_template('visualisations_scatter_js_5.html').render() + serialized_opacity + _JINJA_ENV.get_template('visualisations_scatter_js_6.html').render()

    gallery_js = """
        <script>
            const DEMOGRAPHY_DATA = """ + serialized_demography + """;
            const SURVIVAL_DATA = """ + serialized_survival + """;
            const NEWCOMER_DATA = """ + serialized_newcomer + """;
            const TREEMAP_DATA = """ + serialized_treemap + """;
            const GUMILYOV_DATA = """ + serialized_gumilyov + """;
            const KEYWORD_DIV_DATA = """ + serialized_keyword_div + """;
            const CLOSEDNESS_DATA = """ + serialized_closedness + """;
            const ONLINE_DATA = """ + serialized_online + """;
            const VIS041_DATA = """ + serialized_vis041 + """;
            const VIS042_DATA = """ + serialized_vis042 + """;

            const VIS038_DATA = """ + serialized_vis038 + """;
            const VIS039_DATA = """ + serialized_vis039 + """;
            const VIS040_DATA = """ + serialized_vis040 + """;

            const VIS035_DATA = """ + serialized_vis035 + """;
            const VIS036_DATA = """ + serialized_vis036 + """;
            const VIS037_DATA = """ + serialized_vis037 + """;

            const VIS031_DATA = """ + serialized_vis031 + """;
            const VIS032_DATA = """ + serialized_vis032 + """;
            const VIS033_DATA = """ + serialized_vis033 + """;
            const VIS034_DATA = """ + serialized_vis034 + """;

            const VIS024_DATA = """ + serialized_vis024 + """;
            const VIS025_DATA = """ + serialized_vis025 + """;
            const VIS026_DATA = """ + serialized_vis026 + """;
            const VIS027_DATA = """ + serialized_vis027 + """;
            const VIS028_DATA = """ + serialized_vis028 + """;
            const VIS029_DATA = """ + serialized_vis029 + """;
            const VIS030_DATA = """ + serialized_vis030 + """;

            const VIS020_DATA = """ + serialized_vis020 + """;
            const VIS021_DATA = """ + serialized_vis021 + """;
            const VIS022_DATA = """ + serialized_vis022 + """;
            const VIS023_DATA = """ + serialized_vis023 + """;

            const VIS016_DATA = """ + serialized_vis016 + """;
            const VIS018_DATA = """ + serialized_vis018 + """;
            const VIS019_DATA = """ + serialized_vis019 + _JINJA_ENV.get_template('visualisations_gallery_js.html').render()
    body = body + scatter_js + gallery_js
    write_text(
        "findings/visualisations.html",
        page_shell(
            f"Интерактивный атлас визуализаций | {SITE_NAME}",
            "Единый каталог всех интерактивных аналитических визуализаций индологического архива с постоянными идентификаторами (ID).",
            "findings/visualisations.html",
            body,
            [page_data("Интерактивный атлас визуализаций", "Единый каталог всех интерактивных аналитических визуализаций с ID.", "findings/visualisations.html"), make_breadcrumbs([("Главная", ""), ("Атлас визуализаций", "findings/visualisations.html")])],
        ),
    )


def generate_generations_page(data):
    scholars = data.get("scholars", [])
    grouped = defaultdict(list)
    for scholar in scholars:
        grouped[scholar.get("generation_code")].append(scholar)

    def scholar_name(scholar):
        return scholar.get("full_name_ru") or scholar.get("name") or ""

    def person_card(scholar):
        birth = scholar.get("birth_year")
        death = scholar.get("death_year")
        if birth:
            lifespan = f"{birth}-{death}" if death else f"род. {birth}"
        else:
            lifespan = "год рождения не установлен"
        return (
            f'<article class="card"><strong><a href="../{profile_href(scholar.get("url_slug"))}">{esc(scholar_name(scholar))}</a></strong>'
            f'<div class="meta">{esc(lifespan)} · {talks_count_label(scholar.get("total_talks") or 0)} · '
            f'{esc(describe_year_span(scholar.get("first_year"), scholar.get("last_year")))}</div></article>'
        )

    # DYNAMIC COHORT SUCCESSION & THEME EVOLUTION ANALYSIS
    scholar_cohort_map = {}
    for s in scholars:
        if s.get("id") and s.get("generation_code"):
            scholar_cohort_map[s["id"]] = s["generation_code"]

    period_mapping = {}
    try:
        with open("analytics_output/expanded_classification_deepseek.csv", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                period_mapping[row["presentation_id"]] = row["period_l2"]
    except Exception:
        pass

    participations = []
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT person_id, presentation_id FROM presentation_person")
        participations = cursor.fetchall()
        conn.close()
    except Exception:
        pass

    cohort_codes = ["pre-1940", "1940s", "1950s", "1960s", "1970s", "1980s", "1990s", "2000s"]
    periods = ["vedic", "classical", "medieval", "colonial", "modern", "contemporary"]
    
    period_names_ru = {
        "vedic": "Веддийский",
        "classical": "Классический",
        "medieval": "Средневековый",
        "colonial": "Колониальный",
        "modern": "Модерн",
        "contemporary": "Современность"
    }
    
    cohort_labels = {
        "pre-1940": "Предшественники (<1940)",
        "1940s": "Когорта Василькова (1940-е)",
        "1950s": "1950-е",
        "1960s": "1960-е",
        "1970s": "1970-е",
        "1980s": "1980-е",
        "1990s": "1990-е",
        "2000s": "Когорта Толчельникова (2000-е)"
    }

    matrix = {c: {p: 0 for p in periods} for c in cohort_codes}
    cohort_totals = {c: 0 for c in cohort_codes}

    for pid, pres_id in participations:
        cohort = scholar_cohort_map.get(pid)
        if cohort in matrix:
            period = period_mapping.get(pres_id)
            if period in periods:
                matrix[cohort][period] += 1
                cohort_totals[cohort] += 1

    cohort_headers_list = []
    for c in cohort_codes:
        label = cohort_labels[c]
        short_label = label.replace("Поколение ", "").replace("Когорта ", "")
        cohort_headers_list.append(
            f'<th>{esc(short_label)}<br><small style="color:var(--soft); font-weight:normal;">(N={cohort_totals[c]})</small></th>'
        )
    cohort_headers = "".join(cohort_headers_list)

    heatmap_rows_list = []
    for p in periods:
        row_html = f'<tr><td class="y-label">{esc(period_names_ru[p])}</td>'
        for c in cohort_codes:
            total = cohort_totals[c]
            cnt = matrix[c][p]
            pct = (cnt / total * 100) if total > 0 else 0
            
            opacity = min(0.85, 0.05 + (pct / 50.0) * 0.80) if pct > 0 else 0.02
            bg_color = f"rgba(98, 174, 146, {opacity:.3f})"
            text_color = "var(--text)" if pct > 15 else "var(--muted)"
            
            row_html += (
                f'<td class="heatmap-cell" style="background-color: {bg_color}; color: {text_color};" '
                f'title="Количество докладов: {cnt} из {total} в когорте {esc(cohort_labels[c])}">'
                f'<span class="heatmap-value">{pct:.1f}%</span>'
                f'<span class="heatmap-count">{cnt} докл.</span>'
                f'</td>'
            )
        row_html += '</tr>'
        heatmap_rows_list.append(row_html)
    heatmap_rows = "".join(heatmap_rows_list)

    # DYNAMIC GENDER REPRESENTATION & DEMOGRAPHIC SUCCESSION ANALYSIS
    male_count_by_cohort = defaultdict(int)
    female_count_by_cohort = defaultdict(int)
    male_presentations_by_year = defaultdict(int)
    female_presentations_by_year = defaultdict(int)

    # Single source of truth: the gender field computed by
    # publication_helpers.classify_gender during site_data generation.
    scholar_gender = {}
    for s in scholars:
        pid = s.get("id")
        gender = {"M": "male", "F": "female"}.get(s.get("gender"))
        if gender:
            scholar_gender[pid] = gender
            cohort = s.get("generation_code")
            if cohort in cohort_codes:
                if gender == "male":
                    male_count_by_cohort[cohort] += 1
                else:
                    female_count_by_cohort[cohort] += 1

    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT pp.person_id, e.year 
            FROM presentation_person pp
            JOIN presentation pr ON pr.presentation_id = pp.presentation_id
            JOIN session s ON s.session_id = pr.session_id
            JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
            JOIN event_day ed ON ed.event_day_id = edv.event_day_id
            JOIN event e ON e.event_id = ed.event_id
        """)
        yearly_records = cursor.fetchall()
        conn.close()
        
        for pid, year in yearly_records:
            g = scholar_gender.get(pid)
            if g == "male":
                male_presentations_by_year[int(year)] += 1
            elif g == "female":
                female_presentations_by_year[int(year)] += 1
    except Exception:
        pass

    pyramid_rows = []
    pyramid_y = 35
    for c in cohort_codes:
        label = cohort_labels[c].replace("Поколение ", "").replace("Когорта ", "")
        m_count = male_count_by_cohort[c]
        f_count = female_count_by_cohort[c]
        
        m_width = m_count * 4.2
        f_width = f_count * 4.2
        
        pyramid_rows.append(f"""
            <text x="300" y="{pyramid_y - 6}" fill="var(--muted)" font-size="10" font-weight="600" text-anchor="middle">{esc(label)}</text>
            <rect x="{300 - m_width:.1f}" y="{pyramid_y:.1f}" width="{m_width:.1f}" height="15" fill="rgba(197, 154, 86, 0.7)" rx="2" class="pyramid-bar"></rect>
            <text x="{300 - m_width - 15:.1f}" y="{pyramid_y + 11:.1f}" fill="var(--soft)" font-size="9" text-anchor="middle">{m_count}</text>
            <rect x="300" y="{pyramid_y:.1f}" width="{f_width:.1f}" height="15" fill="rgba(98, 174, 146, 0.7)" rx="2" class="pyramid-bar"></rect>
            <text x="{300 + f_width + 15:.1f}" y="{pyramid_y + 11:.1f}" fill="var(--soft)" font-size="9" text-anchor="middle">{f_count}</text>
        """)
        pyramid_y += 38
    svg_pyramid = "\n".join(pyramid_rows)

    # Era computations for succession stats
    era_1_female = sum(female_presentations_by_year[y] for y in range(2004, 2011))
    era_1_male = sum(male_presentations_by_year[y] for y in range(2004, 2011))
    era_1_pct = (era_1_female / (era_1_female + era_1_male) * 100) if (era_1_female + era_1_male) > 0 else 0

    era_2_female = sum(female_presentations_by_year[y] for y in range(2011, 2019))
    era_2_male = sum(male_presentations_by_year[y] for y in range(2011, 2019))
    era_2_pct = (era_2_female / (era_2_female + era_2_male) * 100) if (era_2_female + era_2_male) > 0 else 0

    era_3_female = sum(female_presentations_by_year[y] for y in range(2019, 2027))
    era_3_male = sum(male_presentations_by_year[y] for y in range(2019, 2027))
    era_3_pct = (era_3_female / (era_3_female + era_3_male) * 100) if (era_3_female + era_3_male) > 0 else 0

    summary_cards = []
    sections = []
    for cohort in GENERATION_COHORTS:
        members = sorted(grouped.get(cohort["code"], []), key=lambda item: (int(item.get("birth_year") or 0), scholar_name(item)))
        talks = sum(int(item.get("total_talks") or 0) for item in members)
        summary_cards.append(
            f'<article class="card"><strong><a href="#{esc(cohort["code"])}">{esc(cohort["ru"])}</a></strong>'
            f'<div class="metric">{len(members)}</div><div class="meta">{talks_count_label(talks)} в авторских профилях</div></article>'
        )
        sections.append(
            f'<section id="{esc(cohort["code"])}"><h2>{esc(cohort["ru"])} ({len(members)})</h2>'
            f'<div class="grid">{"".join(person_card(scholar) for scholar in members)}</div></section>'
        )
    unknown_members = sorted(grouped.get(None, []), key=scholar_name)
    if unknown_members:
        unknown_talks = sum(int(item.get("total_talks") or 0) for item in unknown_members)
        summary_cards.append(
            '<article class="card"><strong><a href="#unknown">Год рождения не установлен</a></strong>'
            f'<div class="metric">{len(unknown_members)}</div><div class="meta">{talks_count_label(unknown_talks)} в авторских профилях</div></article>'
        )
        sections.append(
            f'<section id="unknown"><h2>Год рождения не установлен ({len(unknown_members)})</h2>'
            '<p>Эти реальные участники восстановлены из программ, но не распределены по поколениям без проверенного биографического источника.</p>'
            f'<div class="grid">{"".join(person_card(scholar) for scholar in unknown_members)}</div></section>'
        )
    known_count = sum(1 for scholar in scholars if scholar.get("birth_year"))

    vasilkov = next((item for item in scholars if "Васильков" in scholar_name(item)), None)
    tolchelnikov = next((item for item in scholars if "Толчельников" in scholar_name(item)), None)
    anchors = []
    for scholar, label in ((vasilkov, "Старший ориентир"), (tolchelnikov, "Младший ориентир")):
        if scholar:
            anchors.append(
                f'<a class="chip" href="../{profile_href(scholar.get("url_slug"))}">{esc(label)}: {esc(scholar_name(scholar))} ({esc(scholar.get("birth_year"))})</a>'
            )

    ctx = {
        "v000": (str(known_count)),
        "v001": (str(len(scholars))),
        "v002": (str(''.join(anchors))),
        "v003": (str(cohort_headers)),
        "v004": (str(heatmap_rows)),
        "v005": (str(svg_pyramid)),
        "v006": (format(era_1_pct, '.1f')),
        "v007": (format(era_2_pct, '.1f')),
        "v008": (format(era_3_pct, '.1f')),
        "v009": (str(''.join(summary_cards))),
        "v010": (str(''.join(sections))),
    }
    body = _JINJA_ENV.get_template("generations_body.html").render(**ctx)
    write_text(
        "generations/index.html",
        page_shell(
            f"Поколения индологов | {SITE_NAME}",
            "Поименное распределение участников программ по поколениям рождения от старшей к младшей когорте.",
            generations_path(),
            body,
            [page_data("Поколения индологов", "Демографические когорты участников программ.", generations_path()), make_breadcrumbs([("Главная", ""), ("Поколения", generations_path())])],
        ),
    )


def generate_collaboration_page(data):
    scholars = data.get("scholars", [])
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    cursor.execute("""
        SELECT presentation_id, COUNT(person_id) as author_count
        FROM presentation_person
        GROUP BY presentation_id
    """)
    pres_author_counts = {r[0]: r[1] for r in cursor.fetchall()}
    
    cursor.execute("""
        SELECT 
            pp.person_id,
            p.display_name,
            pp.presentation_id,
            e.year,
            pp.affiliation_text_raw
        FROM presentation_person pp
        JOIN person p ON p.person_id = pp.person_id
        JOIN presentation pr ON pr.presentation_id = pp.presentation_id
        JOIN session s ON s.session_id = pr.session_id
        JOIN event_day_venue edv ON edv.event_day_venue_id = s.event_day_venue_id
        JOIN event_day ed ON ed.event_day_id = edv.event_day_id
        JOIN event e ON e.event_id = ed.event_id
    """)
    records = cursor.fetchall()
    conn.close()

    def extract_city(text):
        if not text:
            return "Регионы / Ино"
        text_low = text.lower()
        if "санкт-петербург" in text_low or "спб" in text_low or "ленинград" in text_low:
            return "Санкт-Петербург"
        if "москва" in text_low or "мгу" in text_low or "ив ран" in text_low or "вшэ" in text_low:
            return "Москва"
        return "Регионы / Ино"

    scholar_talks = {}
    for pid, name, pres_id, year, affiliation in records:
        city = extract_city(affiliation)
        if pid not in scholar_talks:
            scholar_talks[pid] = {
                "name": name,
                "city": city,
                "years": set(),
                "talks": []
            }
        scholar_talks[pid]["years"].add(int(year))
        scholar_talks[pid]["talks"].append(pres_id)
        if city in ("Москва", "Санкт-Петербург"):
            scholar_talks[pid]["city"] = city

    groups = {
        "Санкт-Петербург": {"solo": {"total": 0, "returned": 0}, "collab": {"total": 0, "returned": 0}},
        "Москва": {"solo": {"total": 0, "returned": 0}, "collab": {"total": 0, "returned": 0}},
        "Регионы / Ино": {"solo": {"total": 0, "returned": 0}, "collab": {"total": 0, "returned": 0}}
    }
    
    collab_scholars_list = []
    
    for pid, s in scholar_talks.items():
        years = sorted(list(s["years"]))
        total_talks = len(s["talks"])
        total_years = len(years)
        returned = total_years >= 2
        has_collaboration = any(pres_author_counts.get(tid, 1) > 1 for tid in s["talks"])
        
        city = s["city"]
        sub_key = "collab" if has_collaboration else "solo"
        if city in groups:
            groups[city][sub_key]["total"] += 1
            if returned:
                groups[city][sub_key]["returned"] += 1
                
        if has_collaboration:
            # find the scholar slug matching this name or pid
            scholar_slug = ""
            matching_s = next((item for item in scholars if item.get("id") == pid), None)
            if matching_s:
                scholar_slug = profile_href(matching_s.get("url_slug"))
                
            collab_scholars_list.append({
                "name": s["name"],
                "talks_count": total_talks,
                "years_count": total_years,
                "city": city,
                "slug": scholar_slug
            })

    collab_leaders = sorted(collab_scholars_list, key=lambda x: x["talks_count"], reverse=True)[:15]

    bars_html = []
    for city, profiles in groups.items():
        solo_total = profiles["solo"]["total"]
        solo_ret = profiles["solo"]["returned"]
        solo_pct = (solo_ret / solo_total * 100) if solo_total > 0 else 0
        
        collab_total = profiles["collab"]["total"]
        collab_ret = profiles["collab"]["returned"]
        collab_pct = (collab_ret / collab_total * 100) if collab_total > 0 else 0
        
        bars_html.append(f"""
            <div class="collab-group">
                <div class="collab-group-title">{esc(city)}</div>
                
                <!-- Solo Bar -->
                <div class="collab-bar-wrapper">
                    <div class="collab-bar-label">Соло-авторы (N={solo_total})</div>
                    <div class="collab-bar-container">
                        <div class="collab-bar solo-bar" style="width: {solo_pct:.1f}%;">
                            <span class="collab-bar-value">{solo_pct:.1f}%</span>
                        </div>
                    </div>
                    <div class="collab-bar-retention">{solo_ret} вернулись</div>
                </div>
                
                <!-- Collaborative Bar -->
                <div class="collab-bar-wrapper">
                    <div class="collab-bar-label">Соавторы (N={collab_total})</div>
                    <div class="collab-bar-container">
                        <div class="collab-bar collab-bar-fill" style="width: {collab_pct:.1f}%;">
                            <span class="collab-bar-value">{collab_pct:.1f}%</span>
                        </div>
                    </div>
                    <div class="collab-bar-retention">{collab_ret} вернулись</div>
                </div>
            </div>
        """)
    bars_markup = "".join(bars_html)

    leader_rows = []
    for idx, leader in enumerate(collab_leaders, 1):
        name_html = f'<a href="../{esc(leader["slug"])}">{esc(leader["name"])}</a>' if leader["slug"] else esc(leader["name"])
        leader_rows.append(f"""
            <tr>
                <td>{idx}</td>
                <td><strong>{name_html}</strong></td>
                <td>{esc(leader["city"])}</td>
                <td>{leader["talks_count"]}</td>
                <td>{leader["years_count"]}</td>
            </tr>
        """)
    leader_table_markup = "".join(leader_rows)

    # BIPARTITE NETWORK GRAPH: City -> Authorship Profile
    bipartite_paths = []
    # Total scholars is ~270. Let's scale to fit height of nodes
    total_scholars_count = sum(groups[c][s]["total"] for c in groups for s in ["solo", "collab"]) or 1
    scale_bipartite = 150.0 / total_scholars_count

    bipartite_left_y = {"Санкт-Петербург": 40, "Москва": 135, "Регионы / Ино": 200}
    bipartite_right_y = {"solo": 40, "collab": 160}

    bipartite_left_offset = {"Санкт-Петербург": 0, "Москва": 0, "Регионы / Ино": 0}
    bipartite_right_offset = {"solo": 0, "collab": 0}

    bipartite_cities = ["Санкт-Петербург", "Москва", "Регионы / Ино"]
    bipartite_statuses = ["solo", "collab"]
    status_ru = {"solo": "Соло-автор", "collab": "Соавторство"}

    for city in bipartite_cities:
        for status in bipartite_statuses:
            count = groups[city][status]["total"]
            if count == 0:
                continue
            
            thickness = max(1.5, count * scale_bipartite)
            
            y_left = bipartite_left_y[city] + bipartite_left_offset[city] + (thickness / 2.0)
            y_right = bipartite_right_y[status] + bipartite_right_offset[status] + (thickness / 2.0)
            
            bipartite_left_offset[city] += thickness + 2.0
            bipartite_right_offset[status] += thickness + 1.0
            
            color = "rgba(98, 174, 146, 0.45)" if status == "collab" else "rgba(197, 154, 86, 0.45)"
            
            bipartite_paths.append(f"""
                <path d="M 170 {y_left:.1f} C 300 {y_left:.1f}, 350 {y_right:.1f}, 480 {y_right:.1f}"
                      fill="none" 
                      stroke="{color}" 
                      stroke-width="{thickness:.1f}" 
                      class="flow-line"
                      title="{esc(city)} → {esc(status_ru[status])}: {count} ученых">
                </path>
            """)
    svg_bipartite = "\n".join(bipartite_paths)

    body = _JINJA_ENV.get_template("collaboration_body.html").render(v000=(str(bars_markup)), v001=(str(svg_bipartite)), v002=(str(leader_table_markup)))
    
    write_text(
        "collaboration/index.html",
        page_shell(
            f"Коллаборативный капитал | {SITE_NAME}",
            "Исследование академического соавторства и показателей возвращаемости докладчиков в отечественной индологии.",
            collaboration_path(),
            body,
            [page_data("Коллаборативный капитал", "Сетевое соавторство и удержание ученых.", collaboration_path()), make_breadcrumbs([("Главная", ""), ("Коллаборация", collaboration_path())])],
        ),
    )


def generate_nlp_page(data, records):
    import pymorphy3
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.decomposition import LatentDirichletAllocation

    morph = pymorphy3.MorphAnalyzer()

    def preprocess(text):
        text = re.sub(r'[^\w\s\-\u0400-\u04FF]', ' ', text.lower())
        text = re.sub(r'\d+', ' ', text)
        tokens = text.split()
        stop_words = {
            'и', 'в', 'во', 'на', 'с', 'со', 'о', 'об', 'обо', 'к', 'ко', 'из', 'от', 'до', 'у', 'для',
            'по', 'за', 'при', 'над', 'под', 'через', 'а', 'но', 'да', 'или', 'же', 'бы', 'ли', 'это',
            'как', 'так', 'что', 'чтобы', 'его', 'ее', 'их', 'он', 'она', 'они', 'мы', 'вы', 'я',
            'the', 'of', 'in', 'and', 'to', 'a', 'for', 'with', 'on', 'at', 'by', 'from', 'an', 'is'
        }
        cleaned = []
        for t in tokens:
            if t in stop_words or len(t) < 2:
                continue
            if re.match(r'^[\u0400-\u04FF\s\-]+$', t):
                lemma = morph.parse(t)[0].normal_form
                cleaned.append(lemma)
            else:
                cleaned.append(t)
        return " ".join(cleaned)

    corpus = []
    original_presentations = []
    
    for r in records:
        title = r.get("title") or ""
        cleaned = preprocess(title)
        corpus.append(cleaned)
        original_presentations.append({
            "id": r.get("presentation_id"),
            "title": title,
            "year": int(r.get("year") or 2004),
            "series": "Зографские" if "Зограф" in (r.get("series") or "") else "Рериховские",
            "author": r.get("author_display_name") or r.get("speaker_name") or "Не указан",
            "slug": r.get("slug") or ""
        })

    import numpy as _np_cache
    from scipy.sparse import csr_matrix
    
    corpus_hash = hashlib.sha256(json.dumps(corpus).encode("utf-8")).hexdigest()
    cache_path = Path("analytics_output/nlp_cache.npz")
    
    lda_fit = False
    if cache_path.exists():
        try:
            with _np_cache.load(cache_path, allow_pickle=False) as saved:
                if str(saved["corpus_hash"]) == corpus_hash:
                    tfidf_matrix = csr_matrix(
                        (saved["tfidf_data"], saved["tfidf_indices"], saved["tfidf_indptr"]),
                        shape=tuple(int(v) for v in saved["tfidf_shape"]),
                    )
                    topic_distributions = _np_cache.asarray(saved["topic_distributions"])
                    topic_terms = json.loads(str(saved["topic_terms_json"]))
                    feature_names = [str(v) for v in saved["feature_names"]]
                    idf_weights = [float(v) for v in saved["idf_weights"]]
                    dominant_topics = topic_distributions.argmax(axis=1)
                    lda_fit = True
        except Exception:
            pass
            
    if not lda_fit:
        vectorizer = TfidfVectorizer(max_df=0.95, min_df=2, max_features=400)
        tfidf_matrix = vectorizer.fit_transform(corpus)
        feature_names = list(vectorizer.get_feature_names_out())
        idf_weights = list(vectorizer.idf_)

        lda = LatentDirichletAllocation(n_components=6, random_state=42, max_iter=10)
        lda.fit(tfidf_matrix)
        
        topic_distributions = lda.transform(tfidf_matrix)
        dominant_topics = topic_distributions.argmax(axis=1)
        
        topic_terms = []
        for topic_idx, topic in enumerate(lda.components_):
            top_features_ind = topic.argsort()[:-10 - 1:-1]
            top_features = [feature_names[i] for i in top_features_ind]
            topic_terms.append(top_features)
            
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        _np_cache.savez(
            cache_path,
            corpus_hash=_np_cache.array(corpus_hash),
            tfidf_data=tfidf_matrix.data,
            tfidf_indices=tfidf_matrix.indices,
            tfidf_indptr=tfidf_matrix.indptr,
            tfidf_shape=_np_cache.array(tfidf_matrix.shape),
            topic_distributions=topic_distributions,
            topic_terms_json=_np_cache.array(json.dumps(topic_terms)),
            feature_names=_np_cache.array(feature_names),
            idf_weights=_np_cache.array(idf_weights, dtype=float),
        )

    topic_titles = [
        "Лингвистика и грамматика",
        "Религия, философия и йога",
        "Текстология, рукописи и каноны",
        "Литературные сюжеты, эпос и поэзия",
        "История, этнография и общество",
        "Культура, искусство и мифология"
    ]

    presentations_payload = []
    for idx, p in enumerate(original_presentations):
        row = tfidf_matrix[idx]
        sparse_vec = {}
        for col_idx in row.indices:
            val = row[0, col_idx]
            sparse_vec[int(col_idx)] = int(val * 100)
            
        p_data = {
            "i": p["id"],
            "t": p["title"],
            "y": p["year"],
            "s": p["series"],
            "a": p["author"],
            "g": p["slug"],
            "v": sparse_vec,
            "t_idx": int(dominant_topics[idx])
        }
        presentations_payload.append(p_data)
        
    nlp_data_js = {
        "vocabulary": feature_names,
        "idf": idf_weights,
        "presentations": presentations_payload,
        "topics": [{"title": topic_titles[i], "terms": topic_terms[i]} for i in range(6)]
    }

    Path("assets").mkdir(exist_ok=True)
    write_text(
        "assets/nlp_data.js",
        f"const NLP_DATA = {json.dumps(nlp_data_js, ensure_ascii=False)};"
    )

    topic_cards_html = []
    for i in range(6):
        topic_cards_html.append(f"""
            <article class="card topic-card" onclick="selectTopic({i})" id="topic-card-{i}" style="cursor: pointer; transition: transform 0.25s, border-color 0.25s;">
                <strong style="font-size: 1.05rem; display: block; margin-bottom: 0.50rem; color: var(--accent2);">{esc(topic_titles[i])}</strong>
                <div class="meta" style="font-size: 0.82rem; line-height: 1.4;">
                    Ключевые слова:<br>
                    <span style="color: var(--text); font-style: italic;">{esc(", ".join(topic_terms[i]))}</span>
                </div>
            </article>
        """)
    topic_cards = "\n".join(topic_cards_html)

    body = _JINJA_ENV.get_template('nlp_body.html').render()
    body = body.replace("{topic_cards}", topic_cards)

    write_text(
        "nlp/index.html",
        page_shell(
            f"Семантический NLP-анализ | {SITE_NAME}",
            "Латентное моделирование тем (LDA) и смысловой векторный поиск по архиву докладов.",
            nlp_path(),
            body,
            [page_data("Семантический NLP-анализ", "Тематическое моделирование и векторный поиск.", nlp_path()), make_breadcrumbs([("Главная", ""), ("NLP-анализ", nlp_path())])],
        ),
    )


GUMILYOV_RHETORIC_EXAMPLES = {
    1: [
        {
            "id": "PRES_2a08c0cb86",
            "logic": "Субъект рассуждения - конкретный канонический текст, «Бхагавадгита», а не вся индийская религиозная мысль. В классической логике это частный предмет с ограниченным объемом: предикаты доклада относятся к одному корпусу и его проблемам изучения.",
            "rhetoric": "Работает топос определения и толкования текста: доклад уточняет, какие проблемы возникают при чтении данного памятника. Аргументация строится как экзегеза, а не как обзор традиции.",
            "boundary": "Это L1, потому что вывод не распространяется на всю традицию бхакти, индуизм или Южную Азию. Не L2: регион или школа не становятся главным родом доказательства. Не L3: нет межцивилизационного или методологического обобщения.",
        },
        {
            "id": "PRES_3dfb43981f",
            "logic": "Предмет задан как один тибетский учебник по теории познания. Его логический объем уже, чем «тибетская эпистемология»: учебник служит индивидуальным носителем тезиса.",
            "rhetoric": "Риторически это разбор источника через топос части и целого: учебник может свидетельствовать о традиции, но сам доклад удерживает доказательство на уровне одного учебного текста.",
            "boundary": "Это L1: тезис проверяется на конкретном учебнике. Не L2, пока не доказывается устройство всей тибетской школьной традиции. Не L3, потому что сравнение с внешними эпистемологиями не является главным выводом.",
        },
        {
            "id": "PRES_764a73ce7c",
            "logic": "Логический субъект - один термин, адхьякша, в индийской традиции. По объему понятия термин является минимальной единицей анализа, даже если его значения встречаются в разных контекстах.",
            "rhetoric": "Используется топос имени и значения: доклад убеждает через семантическое различение, а не через историческую панораму. Это риторика дефиниции, а не риторика синтеза.",
            "boundary": "Это L1, потому что предметом остается терминологический кейс. Не L2: словосочетание «индийская традиция» указывает место употребления, но не делает вывод об устройстве всей традиции. Не L3: нет универсальной теории терминологии.",
        },
        {
            "id": "PRES_457408b87a",
            "logic": "Сравниваются два мыслителя по одному вопросу - возможности рефлексивного акта познания. В логическом отношении это не широкий род, а ограниченный спорный предикат у двух авторов.",
            "rhetoric": "Риторика строится на антитезе и сопоставлении позиций. Такое сравнение остается частным, потому что tertium comparationis задан узко: один эпистемологический вопрос.",
            "boundary": "Это L1: наличие двух имен не повышает уровень автоматически. Не L2, потому что не реконструируется вся школа или традиция. Не L3, потому что нет сопоставления цивилизационных моделей знания.",
        },
        {
            "id": "PRES_92c5268a51",
            "logic": "Субъектом является фигура царя и представления о времени внутри «Махабхараты». Объем доказательства ограничен одним эпическим корпусом и выбранной темой.",
            "rhetoric": "Доклад использует топос примера и внутренней связи: через персонажную фигуру раскрывается смысловая организация текста. Это не панегирический обзор царской власти в Индии.",
            "boundary": "Это L1, потому что вывод связан с «Махабхаратой». Не L2: эпическая традиция в целом не становится предметом доказательства. Не L3: не заявлена сравнительная теория власти и времени.",
        },
        {
            "id": "PRES_6e17572f1f",
            "logic": "Название звучит широко, но субъект вывода - проблема классификации внутри индуистских тантрических школ. Логический род ограничен одной традиционной областью и ее внутренней номенклатурой.",
            "rhetoric": "Это топос деления: доклад выясняет, как различать виды внутри уже заданного рода. Классическая divisio здесь служит инструментом наведения порядка, а не макроисторической схемой.",
            "boundary": "Это L1 как методический кейс внутри одной традиции. Не L2, потому что не описывается историческая конфигурация тантризма как регионального процесса. Не L3, потому что классификация не превращается в общую теорию религий.",
        },
        {
            "id": "PRES_ec5840a950",
            "logic": "Предмет - слово ātman в «Ригведе». В логике это единичный термин в конкретном корпусе, поэтому объем вывода задается пересечением «слово» и «текст».",
            "rhetoric": "Риторически это филологическая quaestio: доклад возвращается к спорному слову и уточняет его значение. Убедительность зависит от цитаты, контекста и различения значений.",
            "boundary": "Это L1, потому что речь идет о слове в одном ведийском корпусе. Не L2: ведийская культура не является самостоятельным объектом обобщения. Не L3: нет общей антропологии понятия «я».",
        },
        {
            "id": "PRES_a8e1a30833",
            "logic": "Логический субъект - перевод Г. С. Лебедева по конкретной рукописи. Даже широкий контекст Калькутты или бенгальской литературы здесь подчинен одному документальному случаю.",
            "rhetoric": "Использован топос свидетельства: рукопись и перевод выступают доказательными объектами. Риторический ход ближе к предварительному сообщению об источнике, чем к синтезу литературной истории.",
            "boundary": "Это L1: доказательство держится на одном переводе и рукописи. Не L2, пока не выводится модель всей бенгальской литературы или колониальной культуры. Не L3, потому что нет глобальной истории перевода.",
        },
        {
            "id": "PRES_20910e0f90",
            "logic": "Субъект - санскритское upa-sru- и один способ гадания. Логический объем сужен до термина и практики, которые проверяются филологически.",
            "rhetoric": "Риторика вопроса «слышать или вслушиваться?» задает апорию и решает ее через различение. Это классический ход refutatio: отвергнуть слишком грубое значение и выбрать более точное.",
            "boundary": "Это L1, потому что объект - терминологический и ритуальный кейс. Не L2: древнеиндийская гадательная традиция в целом не обобщается. Не L3: нет общей теории ритуального слушания.",
        },
        {
            "id": "PRES_37a471ecf5",
            "logic": "Формула «к проблеме» обозначает постановку вопроса, а не доказанную панораму всей древнеиндийской хронологии. В терминах логики это проблемный узел, не родовое обобщение.",
            "rhetoric": "Риторически заголовок использует deliberatio: вынести трудность на обсуждение. Такая постановка может быть важной, но она не равна синтетическому тезису о всем историческом времени Индии.",
            "boundary": "Это L1, потому что аргумент классифицируется как ограниченная методическая проблема. Не L2, если нет развернутой модели региональной хронологической традиции. Не L3, потому что не задана универсальная теория исторического времени.",
        },
    ],
    2: [
        {
            "id": "PRES_9e203d9b3f",
            "logic": "Субъектом выступает не один текст или один ритуал, а взаимоотношение конфессий в средневековом Тамилнаде. Логический объем охватывает региональную историко-религиозную конфигурацию.",
            "rhetoric": "Риторика основана на топосе отношения: важны связи, напряжения и сосуществование групп. Доклад убеждает через описание структуры региональной среды.",
            "boundary": "Это L2, потому что вывод относится к традициям внутри конкретного региона и эпохи. Не L1: предмет шире отдельного памятника. Не L3: рамка не выходит к универсальной модели религиозных цивилизаций.",
        },
        {
            "id": "PRES_3fd8e2489c",
            "logic": "Понятие «кинематографический текст» берется в современной индийской культуре как родовой культурный феномен. Объем сужен Индией и современностью, но явно шире одного фильма.",
            "rhetoric": "Используется топос рода и вида: отдельные фильмы подразумеваются как виды или примеры, а тезис относится к культурному типу. Это риторика культурного обобщения.",
            "boundary": "Это L2: доклад говорит о культурной традиции и ее медиальном языке. Не L1, потому что не ограничен одним произведением. Не L3, потому что не строит общую теорию кино между цивилизациями.",
        },
        {
            "id": "PRES_844f6b86ea",
            "logic": "Предмет - образы фантастических животных как повторяющийся тип в средневековой архитектуре Индии. Логический субъект является классом объектов, привязанным к региону и периоду.",
            "rhetoric": "Риторически это индукция по множеству памятников: примеры должны вести к общему признаку образного языка. Топос сходства важнее анализа одного артефакта.",
            "boundary": "Это L2, потому что вывод охватывает тип изображений в культурно-исторической области. Не L1: один памятник не исчерпывает предмет. Не L3: нет межрегиональной сравнительной архитектурной теории.",
        },
        {
            "id": "PRES_a9e0852a8d",
            "logic": "Субъект - мыслители Бенгальского Возрождения как интеллектуальная среда. Объем понятия совпадает с движением или школой, а не с одной персоной.",
            "rhetoric": "Риторика идет через топос традиции: доклад показывает, как группа интерпретирует наследие. Убедительность строится на общности приемов у нескольких участников среды.",
            "boundary": "Это L2: регионально-историческое движение является главным родом. Не L1, если материал не сведен к одному автору. Не L3, потому что не сравниваются цивилизационные модели возрождения как таковые.",
        },
        {
            "id": "PRES_c305a62ca7",
            "logic": "Институт гутхи рассматривается в древнем и средневековом Непале, то есть как устойчивая социально-религиозная форма в исторической среде. Это класс институтов, а не единичная запись.",
            "rhetoric": "Работает топос причины и функции: институт объясняется через его роль в обществе и культуре. Доклад не просто описывает источник, а выводит правило региональной организации.",
            "boundary": "Это L2, потому что предмет - непальская институциональная традиция. Не L1: он шире одного документа. Не L3: нет сравнения институтов разных цивилизаций.",
        },
        {
            "id": "PRES_22c7444e36",
            "logic": "Субъектом являются символические модели Абсолютного Сознания в кашмирском шиваизме. Логический род - школа и ее концептуальный аппарат.",
            "rhetoric": "Риторика использует топос модели: разные символические формы сводятся к объяснительной схеме. Это не комментарий к одному месту текста, а реконструкция школьной системы.",
            "boundary": "Это L2: вывод работает в пределах философско-религиозной школы. Не L1, потому что предметом является не один трактат. Не L3, потому что методологические вопросы не выводят тезис за пределы традиции.",
        },
        {
            "id": "PRES_523a56fd5b",
            "logic": "Концепция Ишвары сопоставляется в классической йоге и кашмирском шиваизме. Объем включает две школы, объединенные одним понятием.",
            "rhetoric": "Риторический ход - comparatio: сходство и различие выявляются через общий термин. Сравнение работает на уровне традиций, но не поднимается до всемирной типологии теизма.",
            "boundary": "Это L2, потому что предмет шире одного автора и включает школьное сопоставление. Не L1: две системы не служат только иллюстрациями одного текста. Не L3: сравнение остается внутри индийской философской области.",
        },
        {
            "id": "PRES_50a29145a7",
            "logic": "Традиции веротерпимости и универсализма рассматриваются в древней и средневековой Индии. Логический объем задан большим регионом и двумя эпохами.",
            "rhetoric": "Риторика опирается на топос исторической протяженности: отдельные свидетельства складываются в региональную линию. Это индуктивное обобщение, а не частный комментарий.",
            "boundary": "Это L2, потому что тезис относится к индийской историко-культурной традиции. Не L1: предмет не сводится к одному случаю. Не L3: нет сравнения с универсализмом других цивилизаций как главным выводом.",
        },
        {
            "id": "PRES_42588a671c",
            "logic": "Роль буддизма в культурном единстве Азии задает широкий региональный субъект. Это больше, чем локальный кейс, но рамка все еще удержана буддийско-азиатским пространством.",
            "rhetoric": "Риторически работает топос объединяющей причины: буддизм рассматривается как фактор связи. Аргумент синтетичен, но синтез региональный, а не всемирный.",
            "boundary": "Это L2: масштаб азиатский и традиционный. Не L1, потому что речь идет не об одном тексте или монастыре. Не L3, потому что доклад не сравнивает Азию с другими цивилизационными системами.",
        },
        {
            "id": "PRES_80c3a05563",
            "logic": "Формульность индийских дарственных надписей - это признак класса эпиграфических объектов. Логический субъект шире одной надписи и ограничен индийским материалом.",
            "rhetoric": "Доклад использует топос повторения: формула доказывается серией примеров. Индукция выводит правило жанра, а не уникальность отдельного текста.",
            "boundary": "Это L2, потому что предметом является тип документов в традиции. Не L1: одна надпись не была бы достаточной. Не L3: нет общей теории письма или дарения вне индийского корпуса.",
        },
    ],
    3: [
        {
            "id": "PRES_e4b6786e6b",
            "logic": "Субъект - сама методология сравнения индийской и западной эпистемологии. Объем понятия включает две большие интеллектуальные традиции и правила их сопоставления.",
            "rhetoric": "Риторика строится как ars comparandi: доклад задает условия корректного сравнения, то есть говорит не только о материале, но и о методе доказательства.",
            "boundary": "Это L3, потому что вывод претендует на межцивилизационный и методологический уровень. Не L2: рамка не ограничена одной школой или регионом. Не L1: отдельные тексты могут быть примерами, но не предметом уровня.",
        },
        {
            "id": "PRES_54a32921dc",
            "logic": "Генезис рефлексии сравнивается в индийской и европейской философских традициях. Логический субъект - два больших рода философствования и механизм их становления.",
            "rhetoric": "Здесь действует топос причины: визуальные и лингвистические детерминанты объясняют различия традиций. Аргумент просит читателя мыслить на уровне условий возможности.",
            "boundary": "Это L3: сравнение индийского и европейского задает цивилизационный объем. Не L2, потому что это не одна региональная традиция. Не L1, потому что не один автор или трактат является главным предметом.",
        },
        {
            "id": "PRES_9f51b09a94",
            "logic": "Проблема языка ставится между ведантой и европейским романтизмом. Объем вывода пересекает индийскую философскую школу и европейское интеллектуальное движение.",
            "rhetoric": "Риторика основана на аналогии и различении: общий вопрос языка позволяет сопоставить традиции, но различия не растворяются в одном локальном корпусе.",
            "boundary": "Это L3, потому что сравниваются удаленные интеллектуальные миры. Не L2: веданта сама по себе была бы регионально-традиционным уровнем, но европейский романтизм расширяет рамку. Не L1: вопрос не сведен к одному тексту.",
        },
        {
            "id": "PRES_aa4df50cf0",
            "logic": "Древние южноазиатско-африканские связи по данным фольклора и мифологии задают межрегиональный субъект. Объем шире Южной Азии и шире одного корпуса источников.",
            "rhetoric": "Это риторика coniectura и comparatio: по мотивам и мифологическим данным реконструируется связь между большими ареалами. Доказательство работает через сопоставимые признаки.",
            "boundary": "Это L3, потому что предметом является связь крупных регионов. Не L2: рамка не замкнута в одной индийской или африканской традиции. Не L1: отдельный миф здесь только свидетельство.",
        },
        {
            "id": "PRES_74cd40949e",
            "logic": "Понятие фундаментальности в индологии - метапонятие дисциплины. Логический субъект находится выше отдельных объектов: речь о критерии, по которому наука оценивает собственные основания.",
            "rhetoric": "Риторика философская и методологическая: доклад использует топос определения, но определяет не термин источника, а принцип дисциплинарного знания.",
            "boundary": "Это L3, потому что тезис относится к индологии как способу знания. Не L2: нет одной региональной традиции как главного предмета. Не L1: речь не об одном тексте, авторе или экспедиции.",
        },
        {
            "id": "PRES_7c33afdee0",
            "logic": "«Век Кроноса» и «Сатья-юга» сопоставлены как два вида теории социогенеза. Логический род - представления о происхождении общества в разных культурных системах.",
            "rhetoric": "Риторика род-вид здесь явная: две традиционные фигуры подводятся под общий объяснительный род. Сравнение поддерживается аналогией и контрастом.",
            "boundary": "Это L3: античная и индийская рамки выводят доклад на цивилизационное сопоставление. Не L2, потому что не одна традиция является пределом. Не L1, потому что отдельные мифы служат материалом для общей схемы.",
        },
        {
            "id": "PRES_15b5fbdc83",
            "logic": "Вопрос «что отличает индийскую эпистемическую культуру от западной» прямо задает два цивилизационных рода. Предикат относится к способу производства знания, а не к частному тексту.",
            "rhetoric": "Риторически это distinctio: доклад ищет существенное отличие, а не случайный признак. Такая форма требует широкого набора оснований и сравнительной рамки.",
            "boundary": "Это L3, потому что главный вывод различает индийскую и западную эпистемические культуры. Не L2: индийская культура не рассматривается изолированно. Не L1: отдельные примеры не определяют уровень.",
        },
        {
            "id": "PRES_af42ca8e9f",
            "logic": "«2400 лет фейковой индологии» задает длинную историю представлений об Индии. Объем вывода охватывает не один период и не одну традицию, а устойчивый трансисторический образ.",
            "rhetoric": "Риторика использует топос опровержения: мифы об Индии выставляются как ложные или искаженные мнения, которые нужно разоблачить на большой временной шкале.",
            "boundary": "Это L3: масштаб длительный, межкультурный и дисциплинарный. Не L2, потому что речь не только об индийской региональной традиции. Не L1, потому что один миф или один автор не исчерпывает тезис.",
        },
        {
            "id": "PRES_a8e1d07658",
            "logic": "Скифский язык, топонимы Скифии и Центральной Азии, индоевропейские языки и заимствования из Индии и Понта задают сеть регионов и языковых семей. Логический субъект межрегионален.",
            "rhetoric": "Аргумент строится как accumulatio: языковые и топонимические признаки складываются в картину культурных перемещений. Риторическая сила - в соединении разнородных свидетельств.",
            "boundary": "Это L3, потому что рамка выходит за одну страну, один язык и одну традицию. Не L2: Центральная Азия и Индия не являются единственным пределом, подключена индоевропейская перспектива. Не L1: ни один топоним не является главным предметом.",
        },
        {
            "id": "PRES_42ff807ebd",
            "logic": "Переоценка методологических подходов к исследованию индийской философии - метауровень дисциплины. Субъектом являются способы исследования, а не отдельная школа философии.",
            "rhetoric": "Риторика критическая: через книгу Адлури и Багчи пересматриваются основания немецкой индологии и современного метода. Это refutatio и iudicium на уровне научной традиции.",
            "boundary": "Это L3, потому что доклад оценивает методологические рамки исследования. Не L2: индийская философия здесь не просто региональный объект. Не L1: конкретная книга является поводом, но вывод относится к способу исследования.",
        },
    ],
}


def render_gumilyov_rhetoric_examples(records_by_id):
    sections = []
    for level in (1, 2, 3):
        meta = GUMILYOV_LEVELS[level]
        cards = []
        for index, example in enumerate(GUMILYOV_RHETORIC_EXAMPLES[level], start=1):
            pid = example["id"]
            talk = records_by_id.get(pid)
            if not talk:
                continue
            path = presentation_path(pid, talk.get("title"))
            cards.append(
                f"""
                <article class="talk">
                    <strong>{index}. <a href="../{esc(path)}">{esc(talk.get("title"))}</a></strong>
                    <div class="meta">L{level} {esc(meta["short_ru"])} · {esc(series_label(talk.get("series_key"), "ru"))} {esc(talk.get("year"))} · {scholar_links_html(talk, "../")}</div>
                    <p><strong>Логика:</strong> {esc(example["logic"])}</p>
                    <p><strong>Риторика:</strong> {esc(example["rhetoric"])}</p>
                    <p><strong>Почему не другой уровень:</strong> {esc(example["boundary"])}</p>
                </article>
                """
            )
        sections.append(
            f"""
            <h3>L{level} {esc(meta["ru"])}: 10 мотивировок</h3>
            <section class="list">{"".join(cards)}</section>
            """
        )
    return f"""
        <section id="logic-rhetoric-examples">
            <h2>Почему доклад попадает именно в этот уровень</h2>
            <p>Ниже уровень читается через классическую логику и риторику: что является субъектом доказательства, каков объем понятия, каким топосом строится убеждение и где проходит граница с соседними уровнями. Это не оценка качества доклада, а объяснение масштаба вывода.</p>
        </section>
        {"".join(sections)}
    """


def generate_gumilyov_pages(data, records):
    records_by_id = presentation_records_by_id(records)
    unique_records = list(records_by_id.values())
    grouped = defaultdict(list)
    for talk in unique_records:
        level, _meta = gumilyov_meta(talk.get("gumilyov_scale"))
        grouped[level].append(talk)
    for talks in grouped.values():
        talks.sort(key=lambda rec: (int(rec.get("year") or 0), rec.get("series_key") or "", rec.get("title") or ""))

    cards = []
    for level in sorted(GUMILYOV_LEVELS):
        if level == 0 and not grouped.get(level):
            continue
        meta = GUMILYOV_LEVELS[level]
        count = len(grouped.get(level, []))
        cards.append(
            f"""
            <article class="card">
                <strong><a href="../{gumilyov_path(level)}">L{level} {esc(meta["ru"])}</a></strong>
                <div class="metric">{count}</div>
                <div class="meta">{esc(meta["description"])}</div>
            </article>
            """
        )

        body = f"""
        <header>
            <h1>L{level} {esc(meta["ru"])}</h1>
            <p>{esc(meta["description"])}</p>
        </header>
        <aside class="caveat-block" role="note" aria-label="Gumilyov classification notice">
            <strong>Примечание о классификации</strong>
            <p>Уровень Гумилева обозначает масштаб аргумента, а не географию или язык материала. Полный расширенный корпус прошел DeepSeek-разметку и отдельный строгий аудит предварительных L2/L3; частный ритуал, экспедиция, текст или языковой кейс остаются L1 даже при упоминании региона или традиции. Уровень не является оценкой качества доклада.</p>
            <div class="chip-list"><a class="chip" href="../classification-criteria.html">Обновленные критерии</a></div>
        </aside>
        <section class="list">
            {''.join(talk_card(t, '../') for t in grouped.get(level, []))}
        </section>
        """
        write_text(
            gumilyov_path(level),
            page_shell(
                f"L{level} {meta['ru']} | {SITE_NAME}",
                meta["description"],
                gumilyov_path(level),
                body,
                [page_data(f"L{level} {meta['ru']}", meta["description"], gumilyov_path(level)), make_breadcrumbs([("Главная", ""), ("Гумилев", "gumilyov/"), (f"L{level}", gumilyov_path(level))])],
            ),
        )

    # Remove stale level pages this build no longer writes (an empty-level
    # page left on disk keeps re-entering the on-disk sitemap globs and can
    # carry links to records that have since left the corpus).
    written_level_names = {
        Path(gumilyov_path(level)).name
        for level in sorted(GUMILYOV_LEVELS)
        if level != 0 or grouped.get(level)
    }
    for stale in Path("gumilyov").glob("level-*.html"):
        if stale.name not in written_level_names:
            stale.unlink()

    gumilyov_motivation = render_gumilyov_rhetoric_examples(records_by_id)
    index_body = f"""
        <header>
            <h1>Классификация по уровню обобщения</h1>
            <p>Навигационный масштаб доклада по мотивам уровней обобщения Л. Н. Гумилева: от конкретного кейса к региональной традиции и широкому сравнительному уровню.</p>
        </header>
        <section class="grid">{''.join(cards)}</section>
        <aside class="caveat-block" role="note" aria-label="Expert classification notice">
            <strong>Как читать уровни</strong>
            <p>Географическое название, этноним или сопоставление двух объектов сами по себе не превращают доклад в региональное или макроисторическое обобщение. Все 1350 докладов классифицированы заново; предварительные L2/L3 проверены вторым запросом, а редакционная проверка уточнила два оставшихся макрослучая.</p>
            <div class="chip-list"><a class="chip" href="../classification-criteria.html">Критерии и проверенные кейсы</a></div>
        </aside>
        {gumilyov_motivation}
        <section class="link-block">
            <strong>Данные</strong>
            <div class="chip-list">
                <a class="chip" href="../analytics_output/gumilyov_scale.csv">gumilyov_scale.csv</a>
                <a class="chip" href="../analytics_output/classification_overrides.csv">classification_overrides.csv</a>
                <a class="chip" href="../analytics_output/gumilyov_video_comparison.csv">video comparison</a>
            </div>
        </section>
    """
    write_text(
        "gumilyov/index.html",
        page_shell(
            f"Классификация Гумилева | {SITE_NAME}",
            "Классификация докладов по уровню обобщения: микро, региональный и глобальный уровни.",
            "gumilyov/",
            index_body,
            [page_data("Классификация Гумилева", "Классификация докладов по уровню обобщения.", "gumilyov/"), make_breadcrumbs([("Главная", ""), ("Гумилев", "gumilyov/")])],
        ),
    )


def load_youtube_rows():
    return load_csv_rows("analytics_output/youtube_video_list.csv")


def load_video_mapping_rows():
    rows = {}
    for row in load_csv_rows("analytics_output/video_presentation_mapping.csv"):
        video_id = clean_text(row.get("video_id") or "")
        if video_id:
            rows[video_id] = row
    return rows


def generate_video_pages(data, records):
    videos = load_youtube_rows()
    mapping = load_video_mapping_rows()
    records_by_id = presentation_records_by_id(records)
    records_by_video_id = defaultdict(list)
    for talk in records_by_id.values():
        for video in talk.get("videos") or []:
            url = video.get("url") or ""
            match = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]+)", url)
            if match:
                records_by_video_id[match.group(1)].append(talk)

    def video_card(row, depth="../"):
        video_id = clean_text(row.get("video_id") or "")
        mapped_records = records_by_video_id.get(video_id, [])
        mapping_row = mapping.get(video_id, {})
        status = mapping_row.get("status") or ("auto" if mapped_records else "unmapped")
        status_label = {
            "auto": "сопоставлено с докладом",
            "manual": "сопоставлено вручную",
            "needs_review": "требует проверки",
            "skip": "служебная/сессионная запись",
            "unmapped": "не сопоставлено",
        }.get(status, status)
        talk_links = []
        for talk in mapped_records:
            talk_links.append(f'<a href="{esc(talk_deep_link(talk, depth))}">{esc(talk.get("title"))}</a>')
        talk_html = f'<div class="meta">Доклад: {" · ".join(talk_links)}</div>' if talk_links else ""
        return f"""
            <article class="card">
                <strong><a href="{esc(row.get("video_url"))}">{esc(row.get("video_title"))}</a></strong>
                <div class="meta">{esc(row.get("playlist_label"))} · позиция {esc(row.get("position"))} · {esc(status_label)}</div>
                {talk_html}
            </article>
        """

    by_year = defaultdict(list)
    for row in videos:
        year = clean_text(row.get("year") or "")
        if year:
            by_year[year].append(row)

    matched = len(records_by_video_id)
    needs_review = sum(1 for row in mapping.values() if row.get("status") == "needs_review")
    skipped = sum(1 for row in mapping.values() if row.get("status") == "skip")
    year_cards = []
    for year, rows in sorted(by_year.items()):
        year_cards.append(
            f'<article class="card"><strong><a href="../{videos_year_path(year)}">YouTube {esc(year)}</a></strong><div class="metric">{len(rows)}</div><div class="meta">видеозаписей в плейлистах</div></article>'
        )
        body = f"""
        <header>
            <h1>YouTube {esc(year)}</h1>
            <p>Видеозаписи, загруженные в соответствующий плейлистовый год. Часть плейлистов содержит записи более ранних сессий, что сохранено в исходной метке плейлиста.</p>
        </header>
        <section class="list">
            {''.join(video_card(row, '../') for row in rows)}
        </section>
        """
        write_text(
            videos_year_path(year),
            page_shell(
                f"YouTube {year} | {SITE_NAME}",
                f"Видеозаписи YouTube по плейлистовому году {year}.",
                videos_year_path(year),
                body,
                [page_data(f"YouTube {year}", f"Видеозаписи YouTube по плейлистовому году {year}.", videos_year_path(year)), make_breadcrumbs([("Главная", ""), ("Видео", "videos/"), (year, videos_year_path(year))])],
            ),
        )

    index_body = f"""
        <header>
            <h1>YouTube-видеозаписи</h1>
            <p>Полный список видеозаписей из YouTube-плейлистов Зографских чтений и проверенные сопоставления с докладами корпуса.</p>
        </header>
        <section class="grid">
            <article class="card"><strong>Всего видео</strong><div class="metric">{len(videos)}</div></article>
            <article class="card"><strong>Сопоставлено с докладами</strong><div class="metric">{matched}</div></article>
            <article class="card"><strong>Требует проверки</strong><div class="metric">{needs_review}</div></article>
            <article class="card"><strong>Сессионные/служебные записи</strong><div class="metric">{skipped}</div></article>
        </section>
        <h2>По годам плейлистов</h2>
        <section class="grid">{''.join(year_cards)}</section>
        <section class="link-block">
            <strong>CSV-выгрузки</strong>
            <div class="chip-list">
                <a class="chip" href="../analytics_output/youtube_video_list.csv">youtube_video_list.csv</a>
                <a class="chip" href="../analytics_output/video_presentation_mapping.csv">video_presentation_mapping.csv</a>
                <a class="chip" href="../analytics_output/youtube_playlist_summary.csv">youtube_playlist_summary.csv</a>
            </div>
        </section>
        <h2>Полный список</h2>
        <section class="list">
            {''.join(video_card(row, '../') for row in videos)}
        </section>
    """
    write_text(
        "videos/index.html",
        page_shell(
            f"Видеозаписи | {SITE_NAME}",
            "Полный список YouTube-видеозаписей и сопоставлений с докладами.",
            "videos/",
            index_body,
            [page_data("Видеозаписи", "Полный список YouTube-видеозаписей и сопоставлений с докладами.", "videos/"), make_breadcrumbs([("Главная", ""), ("Видео", "videos/")])],
        ),
    )


@lru_cache(maxsize=1)
def load_public_id_maps():
    path = Path("public_ids.json")
    if not path.exists():
        return {"scholars": {}, "presentations": {}}
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return {
        "scholars": data.get("scholars", {}),
        "presentations": data.get("presentations", {}),
    }


def public_id_for(kind, entity_id):
    if not entity_id:
        return None
    return load_public_id_maps().get(kind, {}).get(entity_id)


def presentation_detail_body(talk, depth="../", public_id=None):
    pid = clean_text(talk.get("presentation_id") or "")
    presentation_public_id = public_id or public_id_for("presentations", pid)
    speaker_public_ids = []
    seen_speakers = set()
    for speaker_id in [clean_text(talk.get("speaker_id") or "")]:
        if speaker_id and speaker_id not in seen_speakers:
            seen_speakers.add(speaker_id)
            speaker_public_id = public_id_for("scholars", speaker_id)
            if speaker_public_id:
                speaker_public_ids.append(str(speaker_public_id))
    theme = talk.get("theme") or {}
    theme_code = theme.get("code") or "unspecified"
    g_level, g_meta = gumilyov_meta(talk.get("gumilyov_scale"))
    videos = talk.get("videos") or []
    
    meso_items = meso_items_by_code()
    meso_links = [
        f'<a class="chip" href="{depth}{meso_path(code)}">{esc(meso_items[code]["label"])}</a>'
        for code in talk.get("meso_codes", [])
        if code in meso_items
    ]
    
    conference_href = f'{depth}{conference_path(talk.get("series_key"), talk.get("year"))}#{pid}'
    
    city = (talk.get("geography") or {}).get("ru")
    city_html = (
        f'<a class="chip" href="{depth}{city_path(city)}">{esc(city)}</a>'
        if city and city not in ("Не указана", "Not specified")
        else ""
    )
    
    source_url = clean_text(talk.get("source_url") or "")
    source_updated = clean_text(talk.get("program_last_updated") or "")
    source_updated_text = ""
    if source_url and source_updated:
        source_updated_text = " · последнее обновление: " + dt.datetime.strptime(source_updated, "%Y-%m-%d").strftime("%d.%m.%Y")
        
    review = CLASSIFICATION_OVERRIDES.get(pid)
    review_reason = review["reason"] if review else ""
    
    video_links = [
        f'<a class="chip" href="{esc(video.get("url"))}">YouTube</a>'
        for video in videos
    ]
    
    title_note = clean_text(talk.get("title_editorial_note") or "")
    affiliation = clean_text(talk.get("affiliation") or "")
    affiliation_note = clean_text(talk.get("affiliation_note") or "")
    
    template = _JINJA_ENV.get_template("presentation_detail.html")
    return template.render(
        talk=talk,
        depth=depth,
        pid=pid,
        presentation_public_id=str(presentation_public_id) if presentation_public_id else "не присвоен",
        speaker_public_id_text=", ".join(speaker_public_ids) if speaker_public_ids else "не присвоен",
        theme_path=theme_path(theme_code),
        theme_label=theme_label(theme_code, "ru"),
        g_level=g_level,
        g_meta_ru=g_meta["ru"],
        videos=videos,
        meso_links=meso_links,
        conference_href=conference_href,
        series_label=series_label(talk.get("series_key"), "ru"),
        city_html=city_html,
        source_url=source_url,
        source_updated_text=source_updated_text,
        review_reason=review_reason,
        video_links=video_links,
        title_note=title_note,
        affiliation=affiliation,
        affiliation_note=affiliation_note,
        scholar_links_html=scholar_links_html(talk, depth)
    )



def presentation_seo_title(title, public_id):
    prefix = f"ID {public_id}: "
    suffix = f" | {SEO_TITLE_BRAND}"
    available = 65 - len(prefix) - len(suffix)
    compact = clean_text(title)
    if len(compact) > available:
        compact = compact[: max(1, available - 3)].rsplit(" ", 1)[0] + "..."
    return f"{prefix}{compact}{suffix}"


def generate_presentation_pages(records):
    unique_records = list(presentation_records_by_id(records).values())
    public_ids = assign_public_ids(
        "presentations",
        unique_records,
        "presentation_id",
        lambda talk: (
            int(talk.get("year") or 0),
            clean_text(talk.get("date") or ""),
            clean_text(talk.get("series_key") or talk.get("series") or ""),
            int(talk.get("order_in_session") or 0),
            clean_text(talk.get("title") or "").casefold(),
            clean_text(talk.get("presentation_id") or ""),
        ),
    )
    unique_records.sort(key=lambda talk: (-int(talk.get("year") or 0), talk.get("title") or ""))
    year_counts = defaultdict(int)
    cards = []
    written_files = {"index.html"}

    from concurrent.futures import ThreadPoolExecutor

    def process_talk(talk):
        pid = clean_text(talk.get("presentation_id") or "")
        if not pid:
            return None
        public_id = public_ids.get(pid)
        year = int(talk.get("year") or 0)
        title = clean_text(talk.get("title") or "Доклад")
        path = presentation_path(pid, title)
        seo_description = f"ID {public_id}. Доклад: {title}. {series_label(talk.get('series_key'), 'ru')} {talk.get('year')}."
        body = presentation_detail_body(talk, public_id=public_id)
        structured = [
            page_data(title, seo_description, path, page_type="ScholarlyArticle"),
            make_breadcrumbs([("Главная", ""), ("Доклады", "p/"), (title, path)]),
        ]
        
        og_path = f"assets/og/presentation_{public_id}.png"
        from publication_helpers import create_dynamic_og_image
        author_text = clean_text(talk.get("author") or "")
        series_text = series_label(talk.get('series_key'), 'ru')
        create_dynamic_og_image([title, f"Автор: {author_text}" if author_text else "", f"Конференция: {series_text} ({year})"], og_path)
        
        write_text(path, page_shell(presentation_seo_title(title, public_id), seo_description, path, body, structured, custom_og_image=og_path))
        
        card_html = (
            f'<article class="talk"><div class="entry-head"><strong><a href="{esc(Path(path).name)}">{esc(title)}</a></strong>'
            f'<span class="public-id">ID {esc(public_id)}</span></div>'
            f'<div class="meta">{esc(series_label(talk.get("series_key"), "ru"))} {esc(talk.get("year"))} · {scholar_links_html(talk, "../")}</div></article>'
        )
        return year, Path(path).name, card_html

    with ThreadPoolExecutor() as executor:
        results = executor.map(process_talk, unique_records)
        for res in results:
            if res is None:
                continue
            year, filename, card_html = res
            year_counts[year] += 1
            written_files.add(filename)
            cards.append(card_html)

    year_links = [
        f'<a class="chip" href="../conferences/">{esc(year)} · {talks_count_label(count)}</a>'
        for year, count in sorted(year_counts.items(), reverse=True)
    ]
    page_count = max(1, (len(cards) + PRESENTATIONS_PER_PAGE - 1) // PRESENTATIONS_PER_PAGE)
    for page_number in range(1, page_count + 1):
        start = (page_number - 1) * PRESENTATIONS_PER_PAGE
        page_cards = cards[start : start + PRESENTATIONS_PER_PAGE]
        canonical_path = "p/" if page_number == 1 else f"p/page-{page_number}.html"
        written_files.add(Path(canonical_path).name if page_number > 1 else "index.html")
        pagination = "".join(
            (
                f'<span class="chip" aria-current="page">{number}</span>'
                if number == page_number
                else f'<a class="chip" href="{"./" if number == 1 else f"page-{number}.html"}">{number}</a>'
            )
            for number in range(1, page_count + 1)
        )
        index_body = f"""
            <header>
                <h1>Доклады</h1>
                <p>Постоянные страницы уникальных записей программ. Каждый доклад имеет собственный адрес, авторов, рубрику, масштаб аргументации и доступные мезоуровни.</p>
            </header>
            {chip_section("Покрытие по годам", year_links) if page_number == 1 else ""}
            <nav class="chip-list" aria-label="Страницы докладов">{pagination}</nav>
            <section class="list">{''.join(page_cards)}</section>
        """
        page_label = "Доклады" if page_number == 1 else f"Доклады, страница {page_number}"
        write_text(
            canonical_path + ("index.html" if page_number == 1 else ""),
            page_shell(
                f"{page_label} | {SEO_TITLE_BRAND}",
                "Постоянные страницы докладов Зографских и Рериховских чтений.",
                canonical_path,
                index_body,
                [page_data(page_label, "Постоянные страницы докладов.", canonical_path), make_breadcrumbs([("Главная", ""), ("Доклады", "p/")])],
                extra_head=PUBLIC_ID_CSS,
            ),
        )
    for html_path in Path("p").glob("*.html"):
        if html_path.name not in written_files:
            html_path.unlink()


ARGUMENT_SCALE_EXAMPLE_IDS = {
    1: [
        "PRES_2a08c0cb86",
        "PRES_10c2c66c17",
        "PRES_0b727f138c",
        "PRES_09ea1d8846",
        "PRES_0068d49980",
    ],
    2: [
        "PRES_9e203d9b3f",
        "PRES_2048f4153d",
        "PRES_3fd8e2489c",
        "PRES_844f6b86ea",
        "PRES_22c7444e36",
    ],
    3: [
        "PRES_e4b6786e6b",
        "PRES_54a32921dc",
        "PRES_aa4df50cf0",
        "PRES_74cd40949e",
        "PRES_15b5fbdc83",
    ],
}

EXPERT_REVIEW_EXAMPLE_IDS = [
    "PRES_6e17572f1f",
    "PRES_37a471ecf5",
    "PRES_a7d32d94a9",
    "PRES_0c496dfec3",
    "PRES_422410f9af",
]


ARTICLE_STYLE = """
    <style>
        .article-container { max-width: 980px; line-height: 1.7; }
        .article-container h3 { font-size: 1.2rem; color: var(--text); margin: 1.8rem 0 0.75rem; }
        .article-container p, .article-container li { color: var(--muted); }
        .article-container li { margin-bottom: 0.6rem; }
        .note { border-left: 3px solid var(--accent); background: var(--panel); padding: 1rem 1.25rem; border-radius: 0 8px 8px 0; margin: 1.5rem 0; color: var(--muted); }
        .warning-note { border-left-color: #f87171; }
        .two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; margin: 1.5rem 0; }
        .three-col { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 1rem; margin: 1.5rem 0; }
        .mini-card { border: 1px solid var(--border); border-radius: 8px; padding: 1rem; background: var(--panel); }
        .mini-card strong { color: #fff; }
        .mini-card .kicker { color: var(--soft); display: block; font-size: 0.78rem; letter-spacing: 0; text-transform: uppercase; margin-bottom: 0.35rem; }
        .evidence-badges { display: flex; flex-wrap: wrap; gap: 0.5rem; margin: 1rem 0 1.5rem; }
        .badge { border: 1px solid var(--border); border-radius: 999px; color: var(--muted); background: var(--panel); padding: 0.25rem 0.7rem; font-size: 0.82rem; }
        .badge strong { color: #fff; }
        table.data { width: 100%; border-collapse: collapse; margin: 1rem 0 1.5rem; font-size: 0.92rem; }
        table.data th, table.data td { border-bottom: 1px solid var(--border); padding: 0.65rem 0.5rem; text-align: left; vertical-align: top; }
        table.data th { color: #fff; font-weight: 600; }
        table.data td { color: var(--muted); }
        .article-figure { width: 100%; max-width: 100%; height: auto; border-radius: 12px; margin: 2rem 0 1rem; border: 1px solid var(--border); box-shadow: 0 10px 30px rgba(0,0,0,0.3); background: #101513; }
        .article-caption { font-size: 0.9rem; color: var(--soft); margin-bottom: 2rem; font-style: italic; }
        .article-container blockquote { border-left: 4px solid var(--accent); background: var(--panel); padding: 1rem 1.5rem; margin: 2rem 0; border-radius: 0 8px 8px 0; font-style: italic; color: var(--muted); }
        .lang-switch { margin-top: 1rem; }
        .lang-switch a { display: inline-block; border: 1px solid var(--border); border-radius: 999px; padding: 0.35rem 0.8rem; text-decoration: none; color: var(--text); background: var(--panel); }
        @media (max-width: 760px) { .two-col, .three-col { grid-template-columns: 1fr; } table.data { font-size: 0.84rem; } }
    </style>
"""


SENIOR_STATUS_RU = {
    "active_or_current_profile": "активный/текущий профиль",
    "external_activity_after_2022": "внешняя активность после 2022",
    "biographical_profile_no_death_marker": "биографический профиль без отметки смерти",
    "needs_stronger_biographical_source": "нужен более сильный источник",
}


SENIOR_STATUS_EN = {
    "active_or_current_profile": "active/current profile",
    "external_activity_after_2022": "external activity after 2022",
    "biographical_profile_no_death_marker": "biographical profile without a death marker",
    "needs_stronger_biographical_source": "stronger source needed",
}


def _senior_absence_rows(audit_rows, cohort, bio_rows=None, lang="ru", exclude_person_ids=None):
    exclude_person_ids = exclude_person_ids or set()
    selected = [
        row for row in audit_rows
        if row.get("cohort") == cohort and row.get("person_id") not in exclude_person_ids
    ]
    bio_by_person = {row.get("person_id"): row for row in (bio_rows or [])}
    labels = SENIOR_STATUS_EN if lang == "en" else SENIOR_STATUS_RU

    def sort_key(row):
        try:
            talks = int(row.get("talks_before_threshold") or 0)
        except (TypeError, ValueError):
            talks = 0
        return (-talks, row.get("display_name") or "")

    selected.sort(key=sort_key)
    rows = []
    for row in selected:
        bio = bio_by_person.get(row.get("person_id"), {})
        status = labels.get(bio.get("external_status"), bio.get("external_status") or "review")
        source_url = bio.get("source_url") or ""
        source_title = bio.get("source_title") or ("source" if lang == "en" else "источник")
        source_cell = f'<a href="{esc(source_url)}">{esc(source_title)}</a>' if source_url else esc(status)
        rows.append(
            f"<tr><td>{esc(row.get('display_name'))}</td>"
            f"<td>{esc(row.get('birth_year'))}</td>"
            f"<td>{esc(row.get('talks_before_threshold'))}</td>"
            f"<td>{esc(row.get('last_year'))}</td>"
            f"<td>{esc(status)}<br>{source_cell}</td></tr>"
        )
    return "".join(rows)


# --- "Indology in Russia" / "Sanskritology in Russia" sections (H473, Phase 1) ---
# R5: the umbrella is Indology; Sanskritology is a FACET over the same person
# spine, not a second database. Both pages are two views over one graph, so both
# are built by one function parameterised by `facet`.

SECTION_TENTATIVE_BELOW = 0.8


def _facet_scholars(scholars, facet):
    """Scholars in the facet, plus the confidence split. facet=None -> umbrella."""
    if facet is None:
        selected = [s for s in scholars if any(
            d.get("code") != "unattested" for d in (s.get("disciplines") or [])
        )]
        return selected, [], []
    selected, confident, tentative = [], [], []
    for scholar in scholars:
        for entry in scholar.get("disciplines") or []:
            if entry.get("code") != facet:
                continue
            selected.append(scholar)
            if (entry.get("confidence") or 0) >= SECTION_TENTATIVE_BELOW:
                confident.append(scholar)
            else:
                tentative.append(scholar)
            break
    return selected, confident, tentative


def _section_stat_cards(cards):
    items = "".join(
        f'<article class="card"><strong>{esc(title)}</strong>'
        f'<div class="metric">{esc(str(value))}</div>'
        f'<div class="meta">{esc(note)}</div></article>'
        for title, value, note in cards
    )
    return f'<section class="grid">{items}</section>'


def _discipline_table(scholars):
    counts = Counter()
    tentative = Counter()
    labels = {}
    for scholar in scholars:
        for entry in scholar.get("disciplines") or []:
            code = entry.get("code")
            if code == "unattested":
                continue
            counts[code] += 1
            labels[code] = entry.get("label_ru") or code
            if (entry.get("confidence") or 0) < SECTION_TENTATIVE_BELOW:
                tentative[code] += 1
    rows = "".join(
        f"<tr><td>{esc(labels[code])}</td><td>{n}</td><td>{tentative[code]}</td></tr>"
        for code, n in counts.most_common()
    )
    return (
        '<table class="data-table"><thead><tr><th>Дисциплина</th>'
        "<th>Персон</th><th>из них предварительно</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def _generation_table(scholars, generation_stats):
    in_facet = Counter(s.get("generation_code") for s in scholars if s.get("generation_code"))
    rows = []
    for row in generation_stats:
        code = row.get("code")
        if not in_facet.get(code):
            continue
        rows.append(f"<tr><td>{esc(row.get('label_ru'))}</td><td>{in_facet[code]}</td></tr>")
    unknown = sum(1 for s in scholars if not s.get("generation_code"))
    if unknown:
        rows.append(f"<tr><td>Год рождения не установлен</td><td>{unknown}</td></tr>")
    return (
        '<table class="data-table"><thead><tr><th>Поколение</th><th>Персон</th></tr>'
        f"</thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _city_table(geography_stats, limit=12):
    rows = "".join(
        f"<tr><td>{esc(row.get('ru'))}</td><td>{esc(row.get('count'))}</td></tr>"
        for row in geography_stats[:limit]
    )
    return (
        '<table class="data-table"><thead><tr><th>Город</th><th>Упоминаний в аффилиациях</th>'
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )


def _scholar_links(scholars, limit=40):
    ordered = sorted(
        scholars,
        key=lambda s: (-(s.get("total_talks") or 0), clean_text(s.get("full_name_ru") or s.get("name"))),
    )[:limit]
    chips = "".join(
        f'<a class="chip" href="s/{esc(s["url_slug"])}.html">'
        f'{esc(s.get("full_name_ru") or s.get("name"))}</a>'
        for s in ordered
        if s.get("url_slug")
    )
    return f'<div class="chip-row">{chips}</div>'


def generate_section_pages(data):
    scholars = data.get("scholars", [])
    summary = data.get("summary", {})
    generation_stats = data.get("generation_stats", [])
    geography_stats = data.get("geography_stats", [])

    both_series = sum(
        1 for s in scholars if (s.get("zograf_talks") or 0) and (s.get("roerich_talks") or 0)
    )
    memorial_total = sum(1 for s in scholars if s.get("death_year"))
    years_covered = int(summary.get("years_covered", 0) or 0)

    sections = [
        {
            "facet": None,
            "path": "indologiya-v-rossii.html",
            "title": "Индология в России",
            "sibling": ("Санскритология в России", "sanskritologiya-v-rossii.html"),
            "lead": (
                "Зонтичный раздел: люди, их деятельность и достижения в российской индологии. "
                "Построен по образцу авторского сайта «Дравидология в России» А. М. Дубянского, "
                "но поверх реляционной базы, а не только очерка."
            ),
        },
        {
            "facet": "sanskritology",
            "path": "sanskritologiya-v-rossii.html",
            "title": "Санскритология в России",
            "sibling": ("Индология в России", "indologiya-v-rossii.html"),
            "lead": (
                "Раздел о санскритологии — это фасет внутри «Индологии в России», "
                "а не отдельная база данных. Один спайн персон, одно поле дисциплины, "
                "два представления над одним графом."
            ),
        },
    ]

    for section in sections:
        facet = section["facet"]
        selected, confident, tentative = _facet_scholars(scholars, facet)
        sibling_title, sibling_path = section["sibling"]

        if facet is None:
            cards = [
                ("Персон", len(selected), "с установленной дисциплиной"),
                ("Доклады", summary.get("unique_presentations", 0), "уникальных, 2004–2026"),
                ("Обе площадки", both_series, "Зографские × Рериховские чтения"),
                ("Мемориальных очерков", memorial_total, "персон с известным годом смерти"),
            ]
            unattested_total = sum(
                1 for s in scholars
                if all(d.get("code") == "unattested" for d in (s.get("disciplines") or [{}]))
            )
            facet_note = (
                f'<p>Раздел охватывает {len(selected)} '
                f'{ru_plural(len(selected), "персону", "персоны", "персон")}, '
                "засвидетельствованных программами Зографских и Рериховских чтений за "
                f'{esc(years_covered)} {ru_plural(years_covered, "год", "года", "лет")}. '
                f'Ещё {unattested_total} '
                f'{ru_plural(unattested_total, "персона присутствует", "персоны присутствуют", "персон присутствуют")} '
                "в архиве только институциональными приветствиями, и дисциплина не приписана.</p>"
            )
        else:
            cards = [
                ("Персон в фасете", len(selected), "отнесены к санскритологии"),
                ("Уверенно", len(confident), "уверенность ≥ 0,8"),
                ("Предварительно", len(tentative), "уверенность < 0,8, помечены «(?)»"),
                ("Мемориальных очерков", sum(1 for s in selected if s.get("death_year")), "в фасете"),
            ]
            facet_note = (
                f'<p>В фасет попали {len(selected)} '
                f'{ru_plural(len(selected), "персона", "персоны", "персон")}. '
                "Отнесение выполнено по названиям докладов "
                "и аффилиациям через курируемый кроссволк "
                '<a href="curation/meso_discipline_crosswalk.csv">meso → дисциплина</a> и ручную разметку '
                '<a href="curation/person_disciplines.csv">person_disciplines.csv</a>. '
                "Классификатор ключевых слов при этом не использовался: его кириллические основы "
                "не заякорены и дают ошибку не ниже 7,1% "
                '(<a href="docs/renou-precision-audit.md">аудит точности</a>).</p>'
            )

        body = _JINJA_ENV.get_template(
            'section_body.html'
        ).render(
            v000=(str(esc(section["title"]))),
            v001=(str(esc(section["lead"]))),
            v002=(str(esc(sibling_path))),
            v003=(str(esc(sibling_title))),
            v004=(str(facet_note)),
            v005=(str(_section_stat_cards(cards))),
            v006=(str(_discipline_table(selected))),
            v007=(str(_generation_table(selected, generation_stats))),
            v008=(str(_city_table(geography_stats))),
            v009=(str(_scholar_links(selected)))
        )
        write_text(
            section["path"],
            page_shell(
                f'{section["title"]} | {SITE_NAME}',
                section["lead"],
                section["path"],
                body,
                [
                    page_data(section["title"], section["lead"], section["path"]),
                    make_breadcrumbs([("Главная", ""), (section["title"], section["path"])]),
                ],
                extra_head=ARTICLE_STYLE,
            ),
        )


def generate_sociology_page():
    audit_rows = load_csv_rows("analytics_output/senior_absence_audit.csv")
    bio_rows = load_csv_rows("curation/senior_biographical_verification.csv")
    coauthor_count = len(load_csv_rows("analytics_output/coauthorship_review.csv"))
    network_check_count = len(load_csv_rows("analytics_output/network_robustness_checks.csv"))
    absent_after_2022_ids = {row.get("person_id") for row in audit_rows if row.get("cohort") == "absent_after_2022"}
    absent_after_2022 = _senior_absence_rows(audit_rows, "absent_after_2022", bio_rows)
    absent_in_2026 = _senior_absence_rows(audit_rows, "absent_in_2026", bio_rows, exclude_person_ids=absent_after_2022_ids)
    absent_after_2022_en = _senior_absence_rows(audit_rows, "absent_after_2022", bio_rows, lang="en")
    absent_in_2026_en = _senior_absence_rows(audit_rows, "absent_in_2026", bio_rows, lang="en", exclude_person_ids=absent_after_2022_ids)
    body = _JINJA_ENV.get_template(
        'sociology_body.html'
    ).render(
        v000=(str(absent_after_2022)),
        v001=(str(absent_in_2026)),
        v002=(str(coauthor_count)),
        v003=(str(len(audit_rows))),
        v004=(str(len(bio_rows))),
        v005=(str(network_check_count))
    )
    write_text(
        "sociology.html",
        page_shell(
            f"Социология российской индологии | {SITE_NAME}",
            "Обзорная страница о социологии науки в российской индологии: институции, сетевые сообщества, поколения, конференционные площадки и ограничения данных.",
            "sociology.html",
            body,
            [
                page_data("Социология российской индологии", "Социология науки в российской индологии: институции, поколения, сетевые сообщества.", "sociology.html"),
                make_breadcrumbs([("Главная", ""), ("Социология науки", "sociology.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )
    body_en = _JINJA_ENV.get_template(
        'sociology_en_body.html'
    ).render(
        v000=(str(absent_after_2022_en)),
        v001=(str(absent_in_2026_en)),
        v002=(str(coauthor_count)),
        v003=(str(len(audit_rows))),
        v004=(str(len(bio_rows))),
        v005=(str(network_check_count))
    )
    write_text(
        "sociology-en.html",
        page_shell(
            f"Sociology of Russian Indology | {SITE_NAME}",
            "A field-sociology overview of Russian Indology: institutions, generations, network communities, and review limits.",
            "sociology-en.html",
            body_en,
            [
                page_data("Sociology of Russian Indology", "Institutions, generations, network communities, and review limits.", "sociology-en.html"),
                make_breadcrumbs([("Home", ""), ("Sociology of science", "sociology-en.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )


def _gatekeeping_centrality_block(lang="ru"):
    """Live tables from tools/compute_network_centrality.py (H2411)."""
    summary_path = Path("analytics_output/network_centrality_summary.json")
    summary = {}
    if summary_path.exists():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            summary = {}
    session_rows = load_csv_rows("analytics_output/network_centrality_session.csv")[:10]
    collab_rows = [r for r in load_csv_rows("analytics_output/network_centrality_collaboration.csv") if int(r.get("degree") or 0) > 0][:10]
    bridge_rows = load_csv_rows("analytics_output/network_series_bridges.csv")[:10]
    layers = summary.get("layers") or {}
    n_bridge = summary.get("series_bridge_people", len(load_csv_rows("analytics_output/network_series_bridges.csv")))
    sess_edges = (layers.get("session") or {}).get("undirected_edges", "—")
    collab_edges = (layers.get("collaboration") or {}).get("undirected_edges", "—")
    event_edges = (layers.get("event") or {}).get("undirected_edges", "—")

    def esc_cell(value):
        return html.escape(str(value if value is not None else ""))

    def person_cell(row):
        name = row.get("display_name") or row.get("person_id") or ""
        return esc_cell(name)

    def table(headers, body_rows):
        th = "".join(f"<th>{esc_cell(h)}</th>" for h in headers)
        trs = []
        for cells in body_rows:
            trs.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        return f'<table class="data"><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table>'

    if lang == "en":
        cards = f"""
            <div class="three-col">
                <div class="mini-card"><span class="kicker">Collaboration edges</span><strong>{esc_cell(collab_edges)}</strong><div>co-presentation pairs (programme lines)</div></div>
                <div class="mini-card"><span class="kicker">Session edges</span><strong>{esc_cell(sess_edges)}</strong><div>same-session co-presence (not co-authorship)</div></div>
                <div class="mini-card"><span class="kicker">Series bridges</span><strong>{esc_cell(n_bridge)}</strong><div>people with talks in both Zograf and Roerich</div></div>
            </div>
            <p class="note">Betweenness is a structural connectivity score, not scholarly quality. Edge types are never mixed into one undifferentiated network (see <code>analytics_output/network_robustness_checks.csv</code>). Recipe: <code>python tools/compute_network_centrality.py</code>.</p>
            <h3>Top session-layer betweenness</h3>
            {table(
                ["Scholar", "Betweenness", "Degree", "Series"],
                [[person_cell(r), esc_cell(r.get("betweenness")), esc_cell(r.get("degree")), esc_cell(r.get("series_attended"))] for r in session_rows],
            )}
            <h3>Zograf ↔ Roerich bridges (both series)</h3>
            {table(
                ["Scholar", "Zograf", "Roerich", "Event betweenness", "Co-talk degree"],
                [[person_cell(r), esc_cell(r.get("zograf_talks")), esc_cell(r.get("roerich_talks")), esc_cell(r.get("event_betweenness")), esc_cell(r.get("collaboration_degree"))] for r in bridge_rows],
            )}
            <h3>Collaboration degree (co-presentation partners)</h3>
            {table(
                ["Scholar", "Partners", "Betweenness", "Series"],
                [[person_cell(r), esc_cell(r.get("degree")), esc_cell(r.get("betweenness")), esc_cell(r.get("series_attended"))] for r in collab_rows],
            ) if collab_rows else "<p>No multi-person presentation edges in the current export.</p>"}
            <p class="article-caption">Source CSVs: <code>network_centrality_session.csv</code>, <code>network_centrality_collaboration.csv</code>, <code>network_series_bridges.csv</code>, <code>network_centrality_summary.json</code> (H2411).</p>
        """
    else:
        cards = f"""
            <div class="three-col">
                <div class="mini-card"><span class="kicker">Рёбра коллаборации</span><strong>{esc_cell(collab_edges)}</strong><div>пары со-докладчиков (строка программы)</div></div>
                <div class="mini-card"><span class="kicker">Рёбра сессий</span><strong>{esc_cell(sess_edges)}</strong><div>соприсутствие в сессии (не соавторство)</div></div>
                <div class="mini-card"><span class="kicker">Мосты серий</span><strong>{esc_cell(n_bridge)}</strong><div>участники и Зографа, и Рериха</div></div>
            </div>
            <p class="note">Betweenness — мера структурной связности, а не «качества» учёного. Типы рёбер не смешиваются в один недифференцированный граф (см. <code>analytics_output/network_robustness_checks.csv</code>). Рецепт: <code>python tools/compute_network_centrality.py</code>.</p>
            <h3>Топ by betweenness (слой сессий)</h3>
            {table(
                ["Учёный", "Betweenness", "Степень", "Серии"],
                [[person_cell(r), esc_cell(r.get("betweenness")), esc_cell(r.get("degree")), esc_cell(r.get("series_attended"))] for r in session_rows],
            )}
            <h3>Мосты Зограф ↔ Рерих (обе серии)</h3>
            {table(
                ["Учёный", "Зограф", "Рерих", "Event betweenness", "Степень со-докладов"],
                [[person_cell(r), esc_cell(r.get("zograf_talks")), esc_cell(r.get("roerich_talks")), esc_cell(r.get("event_betweenness")), esc_cell(r.get("collaboration_degree"))] for r in bridge_rows],
            )}
            <h3>Степень коллаборации (партнёры по со-докладу)</h3>
            {table(
                ["Учёный", "Партнёры", "Betweenness", "Серии"],
                [[person_cell(r), esc_cell(r.get("degree")), esc_cell(r.get("betweenness")), esc_cell(r.get("series_attended"))] for r in collab_rows],
            ) if collab_rows else "<p>В текущем экспорте нет рёбер многоавторских докладов.</p>"}
            <p class="article-caption">Источник: <code>network_centrality_session.csv</code>, <code>network_centrality_collaboration.csv</code>, <code>network_series_bridges.csv</code>, <code>network_centrality_summary.json</code> (H2411).</p>
        """
    return cards


def generate_gatekeeping_page():
    centrality_ru = _gatekeeping_centrality_block("ru")
    centrality_en = _gatekeeping_centrality_block("en")
    body = _JINJA_ENV.get_template(
        'gatekeeping_body.html'
    ).render(
        v000=(str(centrality_ru))
    )
    write_text(
        "gatekeeping.html",
        page_shell(
            f"Академический гейткипинг | {SITE_NAME}",
            "Аналитическая статья о социологии науки, конфликте поколений и сетевых посредниках в российской индологии на материале Зографских и Рериховских чтений.",
            "gatekeeping.html",
            body,
            [
                page_data("Академический гейткипинг", "Сетевые посредники, конфликт поколений и институциональные фильтры в российской индологии.", "gatekeeping.html"),
                make_breadcrumbs([("Главная", ""), ("Социология науки", "sociology.html"), ("Академический гейткипинг", "gatekeeping.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )
    body_en = _JINJA_ENV.get_template(
        'gatekeeping_en_body.html'
    ).render(
        v000=(str(centrality_en))
    )
    write_text(
        "gatekeeping-en.html",
        page_shell(
            f"Academic Gatekeeping | {SITE_NAME}",
            "Network mediators, generational conflict, and institutional-filter hypotheses in Russian Indology.",
            "gatekeeping-en.html",
            body_en,
            [
                page_data("Academic Gatekeeping", "Network mediators and institutional-filter hypotheses in Russian Indology.", "gatekeeping-en.html"),
                make_breadcrumbs([("Home", ""), ("Sociology of science", "sociology-en.html"), ("Academic gatekeeping", "gatekeeping-en.html")]),
            ],
            extra_head=ARTICLE_STYLE,
        ),
    )


def generate_classification_criteria_page(records):
    records_by_id = presentation_records_by_id(records)
    classification_rows = {
        row["presentation_id"]: row
        for row in load_csv_rows("analytics_output/expanded_classification_deepseek.csv")
        if row.get("presentation_id")
    }
    audit_rows = {
        row["presentation_id"]: row
        for row in load_csv_rows("analytics_output/expanded_gumilyov_elevated_audit.csv")
        if row.get("presentation_id")
    }

    def example_cards(presentation_ids, audited=False):
        cards = []
        for pid in presentation_ids:
            talk = records_by_id.get(pid)
            if not talk:
                continue
            if audited:
                row = audit_rows.get(pid, {})
                decision = f'L{row.get("preliminary_level", "?")} -> L{row.get("audited_level", "?")} после перепроверки'
            else:
                row = classification_rows.get(pid, {})
                decision = f'L{row.get("gumilyov_level", talk.get("gumilyov_scale", "?"))}'
            cards.append(
                f"""
                <article class="talk">
                    <strong><a href="{esc(presentation_path(pid))}">{esc(talk.get("title"))}</a></strong>
                    <div class="meta">{esc(series_label(talk.get("series_key"), "ru"))} {esc(talk.get("year"))} · {scholar_links_html(talk)} · {esc(decision)}</div>
                    <p>{esc(row.get("rationale") or "")}</p>
                </article>
                """
            )
        return "".join(cards)

    scale_examples = {
        level: example_cards(presentation_ids)
        for level, presentation_ids in ARGUMENT_SCALE_EXAMPLE_IDS.items()
    }
    expert_review_examples = example_cards(EXPERT_REVIEW_EXAMPLE_IDS, audited=True)
    ledger_rows = []
    reviewed_cards = []
    for pid, review in CLASSIFICATION_OVERRIDES.items():
        talk = records_by_id.get(pid)
        if not talk:
            continue
        path = presentation_path(pid)
        theme_code = review["theme_code"]
        meso_labels = [meso_items_by_code()[code]["label"] for code in review["meso_codes"] if code in meso_items_by_code()]
        reviewed_cards.append(
            f"""
            <article class="talk">
                <strong><a href="{esc(path)}">{esc(talk.get("title"))}</a></strong>
                <div class="meta">{esc(theme_label(theme_code, "ru"))} · L{esc(review["gumilyov_level"])} Микро · {esc("; ".join(meso_labels))}</div>
                <p>{esc(review["reason"])}</p>
            </article>
            """
        )
        ledger_rows.append(
            {
                "presentation_id": pid,
                "title": talk.get("title") or "",
                "theme_code": theme_code,
                "theme_label_ru": theme_label(theme_code, "ru"),
                "gumilyov_level": review["gumilyov_level"],
                "meso_codes": "|".join(review["meso_codes"]),
                "meso_labels_ru": "|".join(meso_labels),
                "reason": review["reason"],
            }
        )
    with open("analytics_output/classification_overrides.csv", "w", encoding="utf-8", newline="") as handle:
        ledger_fieldnames = ["presentation_id", "title", "theme_code", "theme_label_ru", "gumilyov_level", "meso_codes", "reason"]
        writer = csv.DictWriter(handle, fieldnames=ledger_fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(ledger_rows)
    body = _JINJA_ENV.get_template(
        'classification_criteria_body.html'
    ).render(
        v000=(str(scale_examples[1])),
        v001=(str(scale_examples[2])),
        v002=(str(scale_examples[3])),
        v003=(str(expert_review_examples)),
        v004=(str(''.join(reviewed_cards)))
    )
    write_text(
        "classification-criteria.html",
        page_shell(
            f"Критерии классификации | {SITE_NAME}",
            "Обновленные критерии рубрик, мезоуровней и масштаба аргументации докладов.",
            "classification-criteria.html",
            body,
            [page_data("Критерии классификации", "Обновленные критерии классификации докладов.", "classification-criteria.html"), make_breadcrumbs([("Главная", ""), ("Критерии классификации", "classification-criteria.html")])],
        ),
    )


def generate_conference_pages(data, records):
    grouped = defaultdict(list)
    for record in records:
        grouped[(record["series_key"], record["year"])].append(record)

    memberships = load_meso_memberships()
    meso_items_by_code = {item["code"]: item for item in load_meso_index()}
    years_by_series = defaultdict(list)
    for series, year in grouped:
        years_by_series[series].append(int(year))
    for series in years_by_series:
        years_by_series[series] = sorted(set(years_by_series[series]))

    cards = []
    for (series, year), participation_records in sorted(grouped.items(), key=lambda item: (item[0][1], item[0][0]), reverse=True):
        talks = list(presentation_records_by_id(participation_records).values())
        path = conference_path(series, year)
        title = f"{series_label(series, 'ru')} {year}"
        source_updated = clean_text(talks[0].get("program_last_updated") if talks else "")
        source_update_label = ""
        if source_updated:
            source_update_label = f' · источник обновлен {esc(dt.datetime.strptime(source_updated, "%Y-%m-%d").strftime("%d.%m.%Y"))}'
        cards.append(f'<article class="card"><strong><a href="../{path}">{esc(title)}</a></strong><div class="meta">{presentation_records_label(len(talks))}{source_update_label}</div></article>')
        series_years = years_by_series.get(series, [])
        current_index = series_years.index(int(year)) if int(year) in series_years else -1
        prev_link = ""
        next_link = ""
        if current_index > 0:
            prev_year = series_years[current_index - 1]
            prev_link = f'<a class="chip" href="../{conference_path(series, prev_year)}">← {esc(series_label(series, "ru"))} {prev_year}</a>'
        if 0 <= current_index < len(series_years) - 1:
            next_year = series_years[current_index + 1]
            next_link = f'<a class="chip" href="../{conference_path(series, next_year)}">{esc(series_label(series, "ru"))} {next_year} →</a>'
        nav_links = "".join(link for link in (prev_link, next_link) if link)
        navigation = chip_section("Соседние конференции", [nav_links] if nav_links else [])
        facets = "".join([
            chip_section("Рубрики конференции", facet_theme_links(talks, "../", 12)),
            chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3)),
            chip_section("Мезоуровни конференции", facet_meso_links(talks, memberships, meso_items_by_code, "../", 12)),
            chip_section("Города конференции", facet_city_links(talks, "../", 10)),
            chip_section("Институции конференции", facet_institution_links(talks, "../", 10)),
        ])
        source_url = clean_text(talks[0].get("source_url") if talks else "")
        source_note = ""
        if source_url:
            modified_text = (
                f' · Последнее обновление источника: {dt.datetime.strptime(source_updated, "%Y-%m-%d").strftime("%d.%m.%Y")}'
                if source_updated
                else ""
            )
            source_note = f"""
        <aside class="caveat-block" role="note" aria-label="Source metadata">
            <strong>Источник программы</strong>
            <p><a href="{esc(source_url)}">Оригинальная страница программы</a>{modified_text}. Дата обновления приводится только тогда, когда она указана на странице источника.</p>
        </aside>
        """
        body = f"""
        <header>
            <h1>{esc(title)}</h1>
            <p>Список докладов, связанных с этой конференцией.</p>
        </header>
        {source_note}
        {navigation}
        {facets}
        <section class="list">
            {''.join(talk_card(t, '../') for t in talks)}
        </section>
        """
        structured = [
            page_data(title, f"Доклады конференции: {title}.", path),
            make_breadcrumbs([("Главная", ""), ("Конференции", "conferences/"), (title, path)]),
        ]
        write_text(path, page_shell(f"{title} | {SITE_NAME}", f"Доклады конференции: {title}.", path, body, structured))

    index_body = f"""
        <header>
            <h1>Конференции</h1>
            <p>Погодовые страницы Зографских и Рериховских чтений.</p>
        </header>
        <section class="link-block">
            <strong>Быстрые входы</strong>
            <div class="chip-list">
                <a class="chip" href="../search.html?q=%D0%97%D0%BE%D0%B3%D1%80%D0%B0%D1%84%D1%81%D0%BA%D0%B8%D0%B5%20%D1%87%D1%82%D0%B5%D0%BD%D0%B8%D1%8F">Зографские чтения</a>
                <a class="chip" href="../search.html?q=%D0%A0%D0%B5%D1%80%D0%B8%D1%85%D0%BE%D0%B2%D1%81%D0%BA%D0%B8%D0%B5%20%D1%87%D1%82%D0%B5%D0%BD%D0%B8%D1%8F">Рериховские чтения</a>
                <a class="chip" href="../search.html?q=2020">2020-е</a>
                <a class="chip" href="../search.html?q=2010">2010-е</a>
            </div>
        </section>
        <section class="grid">{''.join(cards)}</section>
    """
    write_text(
        "conferences/index.html",
        page_shell(
            f"Конференции | {SITE_NAME}",
            "Погодовые страницы Зографских и Рериховских чтений.",
            "conferences/",
            index_body,
            [page_data("Конференции", "Погодовые страницы конференций.", "conferences/"), make_breadcrumbs([("Главная", ""), ("Конференции", "conferences/")])],
        ),
    )


def generate_theme_pages(data, records):
    grouped = defaultdict(list)
    for record in records:
        grouped[(record.get("theme") or {}).get("code", "History")].append(record)

    related_meso_by_theme = defaultdict(list)
    for item in load_meso_index():
        seen_codes = set()
        for label, _count in distribution_entries(item.get("distribution")):
            target = linked_l1_target(label)
            if not target or target[0] != "theme" or target[1] in seen_codes:
                continue
            seen_codes.add(target[1])
            related_meso_by_theme[target[1]].append(item)

    cards = []
    for code, talks in sorted(grouped.items(), key=lambda item: theme_label(item[0], "ru")):
        path = theme_path(code)
        title = theme_label(code, "ru")
        cards.append(f'<article class="card"><strong><a href="../{path}">{esc(title)}</a></strong><div class="meta">{presentation_records_label(len(talks))}</div></article>')
        # Phase 5 caveat block: transparent classification disclaimer
        caveat_block = f"""
        <aside class="caveat-block" role="note" aria-label="Classification notice">
            <strong>Примечание о классификации</strong>
            <p>
                Рубрика назначается по <em>заголовку</em> доклада с помощью словарной эвристики.
                Она показывает, как доклад размечен в рамках конференционного корпуса, а не полный
                исследовательский профиль автора. Один исследователь может появляться в нескольких рубриках.
            </p>
        </aside>"""
        related_meso_links = "".join(
            f'<a class="chip" href="../{meso_path(item["code"])}">{esc(item["label"])} · {talks_count_label(item["count"])}</a>'
            for item in sorted(related_meso_by_theme.get(code, []), key=lambda item: (-item["count"], item["label"]))[:16]
        )
        related_meso_block = f"""
        <section>
            <h2>Связанные мезоуровни</h2>
            <div class="chip-list">{related_meso_links}</div>
        </section>
        """ if related_meso_links else ""
        gumilyov_block = chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3))
        body = f"""
        <header>
            <h1>{esc(title)}</h1>
            <p>Доклады, отнесенные к этой крупной исследовательской рубрике.</p>
        </header>
        {caveat_block}
        {related_meso_block}
        {gumilyov_block}
        <section class="list">
            {''.join(talk_card(t, '../') for t in talks[:250])}
        </section>
        """

        write_text(
            path,
            page_shell(
                f"{title} | {SITE_NAME}",
                f"Доклады и авторы в рубрике: {title}.",
                path,
                body,
                [page_data(title, f"Доклады в рубрике: {title}.", path), make_breadcrumbs([("Главная", ""), ("Рубрики", "themes/"), (title, path)])],
            ),
        )

    # TOPIC CO-OCCURRENCE & INTERDISCIPLINARY BRIDGES NETWORK GRAPH
    theme_names_ru = {
        "linguistics_and_philology": "Лингвистика и филология",
        "religion_and_philosophy": "Религия и философия",
        "literature_and_poetry": "Литература и поэзия",
        "history_and_culture": "История и общество",
        "art_and_material_culture": "Искусство и культура"
    }

    theme_counts = {t: len(grouped.get(t, [])) for t in theme_names_ru}

    scholar_themes = defaultdict(set)
    for code, talks in grouped.items():
        if code in theme_names_ru:
            for t in talks:
                pid = t.get("person_id")
                if pid:
                    scholar_themes[pid].add(code)

    co_occurrence = defaultdict(Counter)
    for pid, themes_set in scholar_themes.items():
        themes_list = list(themes_set)
        for i in range(len(themes_list)):
            for j in range(i + 1, len(themes_list)):
                t1, t2 = themes_list[i], themes_list[j]
                co_occurrence[t1][t2] += 1
                co_occurrence[t2][t1] += 1

    node_coords = {
        "linguistics_and_philology": (300, 70),
        "literature_and_poetry": (470, 180),
        "history_and_culture": (400, 320),
        "art_and_material_culture": (200, 320),
        "religion_and_philosophy": (130, 180)
    }

    max_talks = max(theme_counts.values()) or 1
    max_weight = 1
    for t1 in co_occurrence:
        for t2 in co_occurrence[t1]:
            if co_occurrence[t1][t2] > max_weight:
                max_weight = co_occurrence[t1][t2]

    edges = []
    seen_edges = set()
    for t1 in theme_names_ru:
        for t2 in theme_names_ru:
            if t1 != t2 and (t1, t2) not in seen_edges and (t2, t1) not in seen_edges:
                seen_edges.add((t1, t2))
                weight = co_occurrence[t1].get(t2, 0)
                if weight > 0:
                    x1, y1 = node_coords[t1]
                    x2, y2 = node_coords[t2]
                    
                    thickness = 1.0 + (weight / max_weight) * 12.0
                    opacity = 0.15 + (weight / max_weight) * 0.70
                    
                    stroke_color = "rgba(98, 174, 146, 0.85)" if weight > 15 else "rgba(255, 255, 255, 0.22)"
                    
                    xm, ym = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                    
                    edges.append(f"""
                        <g class="network-edge" data-weight="{weight}">
                            <line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" 
                                  stroke="{stroke_color}" stroke-opacity="{opacity:.3f}" stroke-width="{thickness:.1f}" 
                                  class="edge-line" />
                            <circle cx="{xm}" cy="{ym}" r="11" fill="var(--bg)" stroke="var(--border)" stroke-width="1"></circle>
                            <text x="{xm}" y="{ym + 3.5}" fill="var(--muted)" font-size="9" text-anchor="middle" font-family="monospace">{weight}</text>
                        </g>
                    """)
    edges_markup = "\n".join(edges)

    nodes = []
    for t, (x, y) in node_coords.items():
        count = theme_counts[t]
        radius = 22.0 + (count / max_talks) * 20.0
        
        fill_color = "rgba(98, 174, 146, 0.15)"
        stroke_color = "var(--accent)"
        
        # Display split labels for better spacing
        label_parts = theme_names_ru[t].split(' ')
        first_word = label_parts[0]
        second_word = label_parts[2] if len(label_parts) > 2 else ""
        
        nodes.append(f"""
            <g class="network-node" transform="translate({x}, {y})" title="{esc(theme_names_ru[t])}: {count} докл.">
                <circle r="{radius:.1f}" fill="{fill_color}" stroke="{stroke_color}" stroke-width="2.5" class="node-circle"></circle>
                <text x="0" y="-2" fill="#fff" font-weight="bold" font-size="9.5" text-anchor="middle" pointer-events="none">
                    {esc(first_word)}
                </text>
                {f'<text x="0" y="8" fill="#fff" font-weight="bold" font-size="9.5" text-anchor="middle" pointer-events="none">{esc(second_word)}</text>' if second_word else ''}
                <text x="0" y="19" fill="var(--soft)" font-size="8.5" text-anchor="middle" pointer-events="none">
                    N={count}
                </text>
            </g>
        """)
    nodes_markup = "\n".join(nodes)

    index_body = _JINJA_ENV.get_template(
        'themes_index_body.html'
    ).render(
        v000=(str(edges_markup)),
        v001=(str(nodes_markup)),
        v002=(str(''.join(cards)))
    )
    write_text(
        "themes/index.html",
        page_shell(
            f"Исследовательские рубрики | {SITE_NAME}",
            "Тематические индексы корпуса докладов.",
            "themes/",
            index_body,
            [page_data("Исследовательские рубрики", "Тематические индексы корпуса.", "themes/"), make_breadcrumbs([("Главная", ""), ("Рубрики", "themes/")])],
        ),
    )


def redirect_html(title, canonical_path, target_path):
    LEGACY_REDIRECT_PATHS.add(str(canonical_path).replace("\\", "/"))
    target_url = site_url(target_path)
    target_href = "../" + target_path if "/" in canonical_path else target_path
    return f"""<!doctype html>
<html lang="ru">
<head>
    <meta charset="utf-8">
    <title>{esc(title)} | {esc(SITE_NAME)}</title>
    <meta name="description" content="Страница перенесена в актуальную рубрику архива.">
    <meta name="robots" content="noindex, follow">
    <link rel="canonical" href="{esc(target_url)}">
    <meta http-equiv="refresh" content="0; url={esc(target_href)}">
</head>
<body data-legacy-redirect="true">
    <p>Страница перенесена: <a href="{esc(target_href)}">{esc(title)}</a>.</p>
</body>
</html>
"""


def generate_legacy_theme_redirects():
    redirects = {
        "themes/academichistory.html": ("themes/history-and-culture.html", "История, этнография и общество"),
        "themes/art.html": ("themes/art-and-material-culture.html", "Искусство и материальная культура"),
        "themes/history.html": ("themes/history-and-culture.html", "История, этнография и общество"),
        "themes/linguistics.html": ("themes/linguistics-and-philology.html", "Лингвистика и филология"),
        "themes/philosophy.html": ("themes/religion-and-philosophy.html", "Религия и философия"),
    }
    for old_path, (target_path, title) in redirects.items():
        write_text(old_path, redirect_html(title, old_path, target_path))


def generate_topic_pages(records):
    records_by_id = presentation_records_by_id(records)
    unique_records = list(records_by_id.values())
    cards = []
    for code, topic in NAMED_TOPICS.items():
        pattern = re.compile(topic["pattern"], flags=re.IGNORECASE)
        talks = [talk for talk in unique_records if pattern.search(clean_text(talk.get("title") or ""))]
        talks.sort(key=lambda talk: (int(talk.get("year") or 0), talk.get("series_key") or "", talk.get("title") or ""))
        zograf_count = sum(1 for talk in talks if series_slug(talk.get("series_key")) == "zograf")
        roerich_count = len(talks) - zograf_count
        first_year = talks[0].get("year") if talks else ""
        last_year = talks[-1].get("year") if talks else ""
        year_span = str(first_year) if first_year == last_year else f"{first_year}-{last_year}"
        path = topic_path(code)
        cards.append(
            f'<article class="card"><strong><a href="../{path}">{esc(topic["title"])}</a></strong>'
            f'<div class="metric">{len(talks)}</div>'
            f'<div class="meta">{esc(year_span)} · Зограф: {zograf_count} · Рерих: {roerich_count}</div></article>'
        )
        body = f"""
        <header>
            <h1>{esc(topic["title"])}</h1>
            <p>{esc(topic["description"])}</p>
        </header>
        <section class="grid">
            <article class="card"><strong>Доклады</strong><div class="metric">{len(talks)}</div><div class="meta">Уникальные записи программ</div></article>
            <article class="card"><strong>Период</strong><div class="metric">{esc(year_span)}</div><div class="meta">Годы упоминаний в заголовках</div></article>
            <article class="card"><strong>Зографские чтения</strong><div class="metric">{zograf_count}</div></article>
            <article class="card"><strong>Рериховские чтения</strong><div class="metric">{roerich_count}</div></article>
        </section>
        {chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3))}
        {chip_section("Рубрики", facet_theme_links(talks, "../", 12))}
        {chip_section("Авторы", facet_scholar_links(talks, "../", 16))}
        <aside class="caveat-block" role="note" aria-label="Topic index notice">
            <strong>Принцип включения</strong>
            <p>В список включены доклады, в нормализованном публичном заголовке которых встречается основа имени текста. Он показывает явные упоминания в программе, а не все возможные доклады по сюжету.</p>
        </aside>
        <h2>Доклады по годам</h2>
        <section class="list">
            {''.join(talk_card(talk, '../') for talk in talks)}
        </section>
        """
        write_text(
            path,
            page_shell(
                f"{topic['title']} | {SITE_NAME}",
                f"{topic['title']}: доклады по годам и авторам в программах Зографских и Рериховских чтений.",
                path,
                body,
                [page_data(topic["title"], topic["description"], path), make_breadcrumbs([("Главная", ""), ("Сюжеты", "topics/"), (topic["title"], path)])],
            ),
        )
    body = f"""
        <header>
            <h1>Именные сюжеты и тексты</h1>
            <p>Устойчивые страницы для произведений и текстовых корпусов, явно названных в заголовках докладов.</p>
        </header>
        <section class="grid">{''.join(cards)}</section>
    """
    write_text(
        "topics/index.html",
        page_shell(
            f"Именные сюжеты и тексты | {SITE_NAME}",
            "Устойчивые страницы именованных текстов в корпусе докладов.",
            "topics/",
            body,
            [page_data("Именные сюжеты и тексты", "Устойчивые страницы именованных текстов.", "topics/"), make_breadcrumbs([("Главная", ""), ("Сюжеты", "topics/")])],
        ),
    )


def generate_meso_pages(data, records):
    items = load_meso_index()
    if not items:
        return
    memberships = load_meso_memberships()
    meso_items_by_code = {item["code"]: item for item in items}
    records_by_id = presentation_records_by_id(records)

    def example_links(talks, path, depth="", limit=3):
        links = []
        for talk in talks:
            pid = clean_text(talk.get("presentation_id") or "")
            title = clean_text(talk.get("title") or "")
            if not pid or is_suspicious_short_title(title):
                continue
            links.append(f'<a href="{depth}{path}#{esc(pid)}">{esc(title)}</a>')
            if len(links) >= limit:
                break
        return " · ".join(links)

    cards = []
    written_files = {"index.html"}
    for item in items:
        code = item["code"]
        path = meso_path(code)
        written_files.add(Path(path).name)
        talks = [
            records_by_id[pid]
            for pid in dict.fromkeys(memberships.get(code, []))
            if pid in records_by_id
        ]
        talks.sort(key=lambda rec: (int(rec.get("year") or 0), rec.get("series_label") or "", rec.get("title") or ""))
        zograf_count = sum(1 for talk in talks if talk.get("series_key") == "Zograf")
        roerich_count = sum(1 for talk in talks if talk.get("series_key") == "Roerich")
        examples = example_links(talks, path, "../")
        examples_html = f'<div class="meta">Примеры: {examples}</div>' if examples else ""
        cards.append(
            f'<article class="card"><strong><a href="../{path}">{esc(item["label"])}</a></strong>'
            f'<div class="meta">{esc(item["kind"])} · {talks_count_label(len(talks))} · Зограф: {zograf_count} · Рерих: {roerich_count}</div>{examples_html}</article>'
        )

        zograf_href = search_path(f'{item["label"]} Зографские чтения', "../")
        roerich_href = search_path(f'{item["label"]} Рериховские чтения', "../")
        stats = f"""
        <section class="grid">
            <article class="card"><strong>Доклады</strong><div class="metric">{len(talks)}</div></article>
            <article class="card"><strong><a href="{esc(zograf_href)}">Зографские чтения</a></strong><div class="metric">{esc(str(item["zograf_count"]))}</div></article>
            <article class="card"><strong><a href="{esc(roerich_href)}">Рериховские чтения</a></strong><div class="metric">{esc(str(item["roerich_count"]))}</div></article>
        </section>
        """
        top_terms_links = format_keyword_links(item.get("top_terms"), "../")
        top_terms = f'<div class="link-block"><strong>Ключевые слова:</strong><div class="chip-list">{top_terms_links}</div></div>' if top_terms_links else ""
        distribution_links = format_distribution_links(item.get("distribution"), "../")
        distribution = f'<div class="link-block"><strong>Распределение по крупным рубрикам:</strong><div class="chip-list">{distribution_links}</div></div>' if distribution_links else ""
        related_meso = [
            link
            for link in facet_meso_links(talks, memberships, meso_items_by_code, "../", 16)
            if f'href="../{meso_path(code)}"' not in link
        ][:12]
        related_meso_block = chip_section("Связанные мезоуровни", related_meso)
        page_examples = example_links(talks, "", "", 6)
        examples_block = f"""
        <section>
            <h2>Кликабельные примеры</h2>
            <p>{page_examples}</p>
        </section>
        """ if page_examples else ""
        caveat = """
        <aside class="caveat-block" role="note" aria-label="Meso-level notice">
            <strong>Что такое мезоуровень</strong>
            <p>Это исследовательский коридор между широкой рубрикой и отдельным докладом. Он строится по ключевым словам заголовков: один заголовок может принадлежать нескольким мини-сериям, поэтому списки не являются взаимоисключающими.</p>
        </aside>
        """
        body = f"""
        <header>
            <h1>{esc(item["label"])}</h1>
            <p>{esc(item["kind"])}. Список докладов, попавших в этот мезоуровень по словарю заголовков.</p>
        </header>
        {stats}
        {top_terms}
        {distribution}
        {chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3))}
        {related_meso_block}
        {examples_block}
        {caveat}
        <section class="list">
            {''.join(talk_card(t, '../') for t in talks)}
        </section>
        """
        description = f"{item['label']}: {talks_count_label(len(talks))} в мезоуровневом индексе архива."
        write_text(
            path,
            page_shell(
                f"{item['label']} | {SITE_NAME}",
                description,
                path,
                body,
                [page_data(item["label"], description, path), make_breadcrumbs([("Home", ""), ("Meso-levels", "meso/"), (item["label"], path)])],
            ),
        )

    index_body = f"""
        <header>
            <h1>Мезоуровни</h1>
            <p>Кликабельные исследовательские коридоры: мини-серии, языковые области, корпусные контуры и подразделы лингвистики.</p>
        </header>
        <section class="grid">{''.join(cards)}</section>
    """
    write_text(
        "meso/index.html",
        page_shell(
            f"Meso-level indexes | {SITE_NAME}",
            "Cross-cutting meso-level topic indexes for the Indology Scholars archive.",
            "meso/",
            index_body,
            [page_data("Meso-level indexes", "Cross-cutting topic indexes for the archive.", "meso/"), make_breadcrumbs([("Home", ""), ("Meso-levels", "meso/")])],
        ),
    )
    for stale in Path("meso").glob("*.html"):
        if stale.name not in written_files:
            stale.unlink()


def generate_city_pages(data, records, authority):
    summary = data.get("summary", {})
    coverage = f'{summary.get("start_year")}-{summary.get("end_year")}'
    grouped = defaultdict(list)
    for record in records:
        city = (record.get("geography") or {}).get("ru")
        if city and city not in ("Не указана", "Not specified"):
            grouped[city].append(record)

    memberships = load_meso_memberships()
    meso_items_by_code = {item["code"]: item for item in load_meso_index()}
    city_meta = {
        item["ru"]: {"en": item.get("en"), "lat": item.get("lat"), "lon": item.get("lon")}
        for item in (data.get("geography_stats") or [])
        if item.get("ru")
    }
    places_auth = authority.get("places") or {}

    cards = []
    for city, talks in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
        path = city_path(city)
        cards.append(f'<article class="card"><strong><a href="../{path}">{esc(city)}</a></strong><div class="meta">{presentation_records_label(len(talks))}</div></article>')
        city_desc = f"Доклады учёных и аффилиации: город - {city}. Архив Зографских и Рериховских чтений ({coverage})."
        facets = "".join([
            chip_section("Ведущие авторы", facet_scholar_links(talks, "../", 14)),
            chip_section("Рубрики города", facet_theme_links(talks, "../", 12)),
            chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3)),
            chip_section("Институции города", facet_institution_links(talks, "../", 12)),
            chip_section("Связанные мезоуровни", facet_meso_links(talks, memberships, meso_items_by_code, "../", 12)),
            chip_section("Конференции", facet_conference_links(talks, "../", 12)),
        ])
        body = f"""
        <header>
            <h1>{esc(city)}</h1>
            <p>{esc(city_desc)}</p>
        </header>
        {facets}
        <section class="list">{''.join(talk_card(t, '../') for t in talks[:250])}</section>
        """
        city_geo = city_meta.get(city, {})
        place_node = place_structured_data(
            city_ru=city,
            city_en=city_geo.get("en"),
            geo={"lat": city_geo.get("lat"), "lon": city_geo.get("lon")},
            place_auth=places_auth.get(city),
            canonical_path=path,
        )
        structured = [
            {"@context": "https://schema.org", **place_node},
            page_data(city, city_desc, path),
            make_breadcrumbs([("Home", ""), ("Cities", "cities/"), (city, path)]),
        ]
        write_text(
            path,
            page_shell(
                f"{city} | {SITE_NAME}",
                city_desc,
                path,
                body,
                structured,
            ),
        )

    # GEOGRAPHIC PARADIGM SEGREGATION & CHORD SANKEY DIAGRAM
    theme_mapping = {}
    try:
        with open("analytics_output/theme_codes_final_v2.csv", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                theme_mapping[row["presentation_id"]] = row["l1"]
    except Exception:
        pass

    cities_map = {
        "санкт-петербург": "Санкт-Петербург",
        "спб": "Санкт-Петербург",
        "ленинград": "Санкт-Петербург",
        "москва": "Москва",
        "мгу": "Москва",
        "ив ран": "Москва",
        "вшэ": "Москва"
    }

    theme_names_ru = {
        "linguistics_and_philology": "Лингвистика и филология",
        "religion_and_philosophy": "Религия и философия",
        "literature_and_poetry": "Литература и поэзия",
        "history_and_culture": "История, этнография и общество",
        "art_and_material_culture": "Искусство и культура"
    }

    contingency = {
        "Санкт-Петербург": {t: 0 for t in theme_names_ru},
        "Москва": {t: 0 for t in theme_names_ru}
    }
    
    city_totals = {"Санкт-Петербург": 0, "Москва": 0}

    for record in records:
        aff = record.get("affiliation") or ""
        aff_low = aff.lower()
        
        target_city = None
        for key, val in cities_map.items():
            if key in aff_low:
                target_city = val
                break
        
        if not target_city:
            geo_ru = (record.get("geography") or {}).get("ru")
            if geo_ru in ("Санкт-Петербург", "Москва"):
                target_city = geo_ru
                
        if target_city:
            pres_id = record.get("presentation_id")
            theme = theme_mapping.get(pres_id)
            if theme in theme_names_ru:
                contingency[target_city][theme] += 1
                city_totals[target_city] += 1

    left_positions = {"Санкт-Петербург": 40, "Москва": 220}
    right_positions = {
        "linguistics_and_philology": 30,
        "religion_and_philosophy": 110,
        "literature_and_poetry": 190,
        "history_and_culture": 270,
        "art_and_material_culture": 350
    }

    left_offset = {"Санкт-Петербург": 0, "Москва": 0}
    right_offset = {t: 0 for t in theme_names_ru}
    
    theme_order = ["linguistics_and_philology", "religion_and_philosophy", "literature_and_poetry", "history_and_culture", "art_and_material_culture"]

    paths = []
    max_city_total = max(city_totals.values()) or 1
    scale_factor = 130.0 / max_city_total

    for city in ["Санкт-Петербург", "Москва"]:
        for theme in theme_order:
            count = contingency[city].get(theme, 0)
            if count == 0:
                continue
            
            thickness = max(1.5, count * scale_factor)
            
            y_left = left_positions[city] + left_offset[city] + (thickness / 2.0)
            y_right = right_positions[theme] + right_offset[theme] + (thickness / 2.0)
            
            left_offset[city] += thickness + 2
            right_offset[theme] += thickness + 1
            
            color = "rgba(98, 174, 146, 0.45)" if city == "Санкт-Петербург" else "rgba(197, 154, 86, 0.45)"
            
            paths.append(f"""
                <path d="M 90 {y_left:.1f} C 280 {y_left:.1f}, 420 {y_right:.1f}, 610 {y_right:.1f}"
                      fill="none" 
                      stroke="{color}" 
                      stroke-width="{thickness:.1f}" 
                      class="flow-line"
                      title="{esc(city)} → {esc(theme_names_ru[theme])}: {count} докл.">
                </path>
            """)
    svg_paths = "\n".join(paths)

    index_body = _JINJA_ENV.get_template(
        'cities_index_body.html'
    ).render(
        v000=(str(svg_paths)),
        v001=(str(''.join(cards)))
    )
    write_text(
        "cities/index.html",
        page_shell(
            f"Географические центры | {SITE_NAME}",
            f"Географические центры российской индологии: города, с которыми связаны учёные Зографских и Рериховских чтений ({coverage}).",
            "cities/",
            index_body,
            [page_data("Географические центры", "Географические центры российской индологии.", "cities/"), make_breadcrumbs([("Главная", ""), ("Города", "cities/")])],
        ),
    )


def generate_institution_pages(data, records, authority):
    summary = data.get("summary", {})
    coverage = f'{summary.get("start_year")}-{summary.get("end_year")}'
    grouped = defaultdict(list)
    for record in records:
        institution = normalize_affiliation(record.get("affiliation"))
        if institution:
            grouped[institution].append(record)

    memberships = load_meso_memberships()
    meso_items_by_code = {item["code"]: item for item in load_meso_index()}
    orgs_auth = authority.get("organizations") or {}

    cards = []
    written_files = {"index.html"}
    for institution, talks in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
        path = institution_path(institution)
        written_files.add(Path(path).name)
        cards.append(f'<article class="card"><strong><a href="../{path}">{esc(institution)}</a></strong><div class="meta">{presentation_records_label(len(talks))}</div></article>')
        inst_desc = f"Учёные и доклады: учреждение - {institution}. Архив участия в Зографских и Рериховских чтениях ({coverage})."
        facets = "".join([
            chip_section("Ведущие авторы", facet_scholar_links(talks, "../", 14)),
            chip_section("Рубрики институции", facet_theme_links(talks, "../", 12)),
            chip_section("Уровни Гумилева", facet_gumilyov_links(talks, "../", 3)),
            chip_section("Города", facet_city_links(talks, "../", 10)),
            chip_section("Связанные мезоуровни", facet_meso_links(talks, memberships, meso_items_by_code, "../", 12)),
            chip_section("Конференции", facet_conference_links(talks, "../", 12)),
        ])
        body = f"""
        <header>
            <h1>{esc(institution)}</h1>
            <p>{esc(inst_desc)}</p>
        </header>
        {facets}
        <section class="list">{''.join(talk_card(t, '../') for t in talks[:250])}</section>
        """
        org_node = organization_structured_data(institution, orgs_auth.get(institution), path)
        structured = page_data(
            institution,
            inst_desc,
            path,
            "ProfilePage",
            {"mainEntity": org_node},
        )
        write_text(
            path,
            page_shell(
                f"{institution} | {SITE_NAME}",
                inst_desc,
                path,
                body,
                [structured, make_breadcrumbs([("Home", ""), ("Institutions", "institutions/"), (institution, path)])],
            ),
        )

    index_body = f"""
        <header>
            <h1>Институции</h1>
            <p>Нормализованные страницы организаций и устойчивых аффилиационных кластеров.</p>
        </header>
        <section class="grid">{''.join(cards)}</section>
    """
    write_text(
        "institutions/index.html",
        page_shell(
            f"Институции | {SITE_NAME}",
            f"Организации и научные учреждения российской индологии: институты, кафедры и университеты участников Зографских и Рериховских чтений ({coverage}).",
            "institutions/",
            index_body,
            [page_data("Институции", "Организации российской индологии.", "institutions/"), make_breadcrumbs([("Главная", ""), ("Институции", "institutions/")])],
        ),
    )
    for stale in Path("institutions").glob("*.html"):
        if stale.name not in written_files:
            stale.unlink()


def generate_publication_docs(data):
    docs = {
        "docs.html": (
            "Портал научной документации",
            "Единый портал научной и технической документации архива индологических исследований.",
            _JINJA_ENV.get_template('docs_body.html').render()
        ),
        "hypotheses.html": (
            "Реестр гипотез",
            "Реестр научных гипотез, проверяемых методами дальнего чтения и сетевого анализа.",
            _JINJA_ENV.get_template('hypotheses_body.html').render()
        ),
        "methodology.html": (
            "Methodology",
            "How the archive is built from cached conference programs, normalized names, and derived analytical fields.",
            """
        <header>
            <h1>Methodology</h1>
            <p>The Russian Indological Research Archive employs a structured digital humanities pipeline to transform historical conference programs into a clean, relational research database.</p>
        </header>
        <h2>Data, Metadata, and Derived Fields</h2>
        <p>Our methodology clearly distinguishes between raw primary records, curated metadata, and derived fields:</p>
        <section class="list">
            <article class="card">
                <strong>Primary Source Programs</strong>
                <p>The raw inputs are HTML or text transcriptions of the original printed or online conference programs. These are treated as immutable historical artifacts.</p>
            </article>
            <article class="card">
                <strong>Presentation Records</strong>
                <p>Each presentation is modeled as a distinct event-associated record with a title, session placement, sequence order, date, and time interval.</p>
            </article>
            <article class="card">
                <strong>Normalized Persons</strong>
                <p>Speaker names are extracted and resolved to canonical scholar entities using deterministic matching, resolving spelling variants, typos, and initials to prevent identity splitting or collision.</p>
            </article>
            <article class="card">
                <strong>Normalized Affiliations</strong>
                <p>Program strings are retained as provenance. City-only labels remain geographic signals; an institutional affiliation is published when explicitly stated or supported by a dated, verified trajectory, with tentative open continuations into later gaps marked (?).</p>
            </article>
            <article class="card">
                <strong>Broad Theme Labels</strong>
                <p>Each presentation is classified into one or more high-level research themes (e.g., Art, Linguistics, Philosophy) based on a titles-based heuristic mapping.</p>
            </article>
            <article class="card">
                <strong>Derived Analytics</strong>
                <p>Aggregate counts (total presentations, series overlap, geographic center clusters) are calculated from the relational graph and exported as open datasets.</p>
            </article>
        </section>
        
        <p><em>Note on thematic classification:</em> Presentation themes are mapped directly from the individual talk titles in our corpus and do not represent a scholar's complete lifetime research output or scientific profile.</p>
            """,
        ),
        "data-sources.html": (
            "Data Sources",
            "Primary sources and cached program material used by the archive.",
            """
        <header>
            <h1>Data Sources</h1>
            <p>The archive distinguishes between primary corpus materials representing the actual conference records and external authority databases used for context and entity disambiguation.</p>
        </header>
        
        <h2>Primary Corpus Sources</h2>
        <section class="grid">
            <article class="card">
                <strong>Zograf Readings</strong>
                <div class="meta">Programs and lists of presentations from the St. Petersburg Readings (2004–present). Cached files are stored in html_cache/zograf_*.html.</div>
            </article>
            <article class="card">
                <strong>Roerich Readings</strong>
                <div class="meta">Programs and lists of presentations from the Moscow Readings (2007–present). Cached files are stored in html_cache/roerich_*.html.</div>
            </article>
            <article class="card">
                <strong>Curated Seed Data</strong>
                <div class="meta">Explicit event dates, session chairs, venue configurations, and media mappings are maintained in zograf-roerich-db.md.</div>
            </article>
        </section>

        <h2>External Authority Mappings</h2>
        <p>To link our local corpus with the global scientific web, we match scholars and institutions to external authority files. These external records are treated as verified assertions, not primary data sources:</p>
        <section class="list">
            <article class="card">
                <strong>Authority Overrides</strong>
                <div class="meta">Canonical identifiers, latin names, and manual overrides are loaded from authority_ids.json.</div>
            </article>
            <article class="card">
                <strong>Scholarly & Citation Databases</strong>
                <div class="meta">Optional connections to ORCID, Wikidata, VIAF, OpenAlex, Google Scholar, and РИНЦ/eLIBRARY are recorded when manually verified.</div>
            </article>
            <article class="card">
                <strong>Institutional Registries</strong>
                <div class="meta">Normalized organizations may be linked to ROR or other authority records when a source-backed match exists; city-only programme labels are kept separate.</div>
            </article>
        </section>
            """,
        ),
        "known-limitations.html": (
            "Known Limitations",
            "Known limitations and interpretation notes for the generated archive.",
            _JINJA_ENV.get_template('known_limitations_body.html').render(),
        ),
        "how-to-cite.html": (
            "Цитирование и экспорт",
            "Рекомендации по библиографическому описанию архива, экспорт в BibTeX/RIS, интеграция с Wiki и Obsidian.",
            _JINJA_ENV.get_template("how_to_cite_body.html").render(v000=(str(esc(SITE_NAME))), v001=(str(BUILD_DATE)), v002=(str(SITE_URL))),
        ),
        "metrics-guide.html": (
            "Metrics Guide",
            "How to read and interpret the local participation metrics and research analytics of the archive.",
            """
        <header>
            <h1>Metrics Guide</h1>
            <p>How to read the local participation metrics and research analytics of the archive.</p>
        </header>
        <section class="list">
            <article class="card">
                <strong>Total Talks (Общее число докладов)</strong>
                <p>The total count of presentation records mapped to a scholar. This represents the total observed participation in the indexed conferences (Zograf Readings and Roerich Readings) since 2004.</p>
            </article>
            <article class="card">
                <strong>Series Overlap (Пересечение серий)</strong>
                <p>Indicates the cohort of scholars who participate in both the Zograf Readings (St. Petersburg) and Roerich Readings (Moscow) series. This overlap metric measures the geographic and academic integration between the two primary scientific communities.</p>
            </article>
            <article class="card">
                <strong>Newcomer Rate (Доля новых участников)</strong>
                <p>The percentage of speakers in a given conference year or session who have no recorded talks in any prior years of that series. A higher newcomer rate highlights active academic renewal, open recruitment, or shifting research networks.</p>
            </article>
            <article class="card">
                <strong>Institution Bridge (Институциональные мосты)</strong>
                <p>Identifies speakers and sessions that link different organizations. This highlights structural collaboration or mobility, mapping researchers who hold multiple historical affiliations or bridge distinct centers (e.g. St. Petersburg University and Institute of Oriental Manuscripts).</p>
            </article>
            <article class="card">
                <strong>Theme Diversity (Тематическое разнообразие)</strong>
                <p>Measures how presentations are distributed across different scientific themes (Academic History, Linguistics, Philosophy, Art, History) within a conference or for an institution. A diverse distribution indicates a broad multidisciplinarity, while a low diversity indicates high specialization.</p>
            </article>
            <article class="card">
                <strong>Video Coverage (Видео-покрытие)</strong>
                <p>The percentage of presentation records that have direct video links (e.g., YouTube recordings) mapped. High video coverage enhances the transparency, visibility, and open accessibility of the scholarly presentations.</p>
            </article>
        </section>
            """,
        ),

    }
    extra_heads = {
        "hypotheses.html": """
<meta name="citation_title" content="Hypotheses Registry of Russian Indology: Far Reading and Sociological Analysis">
<meta name="citation_author" content="Gasuns, M. Yu.">
<meta name="citation_author_orcid" content="https://orcid.org/0000-0003-4513-884X">
<meta name="citation_publication_date" content="2026/05/30">
<meta name="citation_online_date" content="2026/05/30">
<meta name="citation_journal_title" content="Russian Indological Research Archive">
<meta name="citation_technical_report_number" content="DOI: 10.5281/zenodo.21360652">
<meta name="citation_language" content="rus">
<meta name="citation_pdf_url" content="https://gasyoun.github.io/IndologyScholars/hypotheses.html">
<meta name="DC.title" content="Hypotheses Registry of Russian Indology: Far Reading and Sociological Analysis">
<meta name="DC.creator" content="Gasuns, M. Yu.">
<meta name="DC.creator.orcid" content="https://orcid.org/0000-0003-4513-884X">
<meta name="DC.issued" content="2026-05-30">
<meta name="DC.relation" content="https://gasyoun.github.io/IndologyScholars/">
<meta name="DC.language" content="rus">
""",
        "how-to-cite.html": """
<meta name="citation_title" content="Citation Guidelines and Linked Open Data Integration for the Russian Indological Research Archive">
<meta name="citation_author" content="Gasuns, M. Yu.">
<meta name="citation_author_orcid" content="https://orcid.org/0000-0003-4513-884X">
<meta name="citation_publication_date" content="2026/05/30">
<meta name="citation_journal_title" content="Russian Indological Research Archive">
<meta name="citation_language" content="rus">
<meta name="DC.title" content="Citation Guidelines and Linked Open Data Integration for the Russian Indological Research Archive">
<meta name="DC.creator" content="Gasuns, M. Yu.">
<meta name="DC.creator.orcid" content="https://orcid.org/0000-0003-4513-884X">
<meta name="DC.issued" content="2026-05-30">
<meta name="DC.language" content="rus">
"""
    }
    for path, (title, desc, body) in docs.items():
        write_text(
            path,
            page_shell(
                f"{title} | {SITE_NAME}",
                desc,
                path,
                body,
                [page_data(title, desc, path), make_breadcrumbs([("Home", ""), (title, path)])],
                extra_head=extra_heads.get(path, ""),
            ),
        )


def generate_sitemap(data, records):
    static_paths = [
        "index.html", "en.html", "search.html", "download-data.html",
        "data-quality.html", "methodology.html", "hypotheses.html", "data-sources.html",
        "known-limitations.html", "how-to-cite.html", "metrics-guide.html",
        "classification-criteria.html", "networks.html", "sociology.html", "sociology-en.html",
        "gatekeeping.html", "gatekeeping-en.html", "known-relationships.html", "indologists.html", "docs.html", "voting.html",
        "indologiya-v-rossii.html", "sanskritologiya-v-rossii.html",
        "nlp/index.html", "collaboration/index.html",
        "IndologyArchive/", "IndologyArchive/dashboard/index.html", "IndologyArchive/dashboard/search.html", "IndologyArchive/dashboard/curated.html"
    ]
    static_paths = sorted(set(static_paths))

    canonical_scholars = {f"s/{scholar['url_slug']}.html" for scholar in data.get("scholars", []) if "url_slug" in scholar}
    canonical_scholars.add("s/index.html")

    scholars_paths = sorted(
        str(p).replace("\\", "/")
        for p in Path("s").glob("*.html")
        if str(p).replace("\\", "/") in canonical_scholars
    )

    canonical_publications = {f"p/{r['slug']}.html" for r in records if "slug" in r}
    canonical_publications.add("p/index.html")

    publications_paths = sorted(
        str(p).replace("\\", "/")
        for p in Path("p").glob("*.html")
        if str(p).replace("\\", "/") in canonical_publications
    )

    taxonomy_paths = []
    for dirname in ("conferences", "themes", "topics", "generations", "meso", "gumilyov", "videos", "findings", "cities", "institutions", "keywords"):
        taxonomy_paths.extend(
            str(p).replace("\\", "/")
            for p in Path(dirname).glob("*.html")
            if str(p).replace("\\", "/") not in LEGACY_REDIRECT_PATHS
        )
    taxonomy_paths = sorted(set(taxonomy_paths), key=lambda p: (p.count("/"), p))

    today_iso = dt.date.today().isoformat()

    def write_sub_sitemap(filename, paths):
        urlset = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        for path in paths:
            if path == "index.html":
                loc = site_url("")
            elif path.endswith("/index.html"):
                loc = site_url(path[:-10])
            else:
                loc = site_url(path)
            urlset.append(f"  <url>\n    <loc>{esc(loc)}</loc>\n  </url>")
        urlset.append("</urlset>")
        write_text(filename, "\n".join(urlset) + "\n")

    write_sub_sitemap("sitemap_static.xml", static_paths)
    write_sub_sitemap("sitemap_scholars.xml", scholars_paths)
    write_sub_sitemap("sitemap_publications.xml", publications_paths)
    write_sub_sitemap("sitemap_taxonomy.xml", taxonomy_paths)

    sitemaps = [
        "sitemap_static.xml", "sitemap_scholars.xml",
        "sitemap_publications.xml", "sitemap_taxonomy.xml",
    ]
    index_xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    ]
    for sm in sitemaps:
        loc = site_url(sm)
        index_xml.append("  <sitemap>")
        index_xml.append(f"    <loc>{esc(loc)}</loc>")
        index_xml.append("  </sitemap>")
    index_xml.append("</sitemapindex>")
    write_text("sitemap.xml", "\n".join(index_xml) + "\n")


def ensure_authority_file():
    path = Path("authority_ids.json")
    seed = {
        "description": "Optional authority identifiers used by generators when known. Add ORCID, Wikidata, VIAF, ROR, preferred Latin names, English alt names, or official URLs without changing code.",
        "persons": {},
        "organizations": {},
        "places": {},
    }
    if not path.exists():
        write_text(path, json.dumps(seed, ensure_ascii=False, indent=2))
        return
    payload = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for key, default in seed.items():
        if key not in payload:
            payload[key] = default
            changed = True
    if changed:
        write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def fetch_db_summary():
    if not Path(DB_PATH).exists():
        return {}
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    summary = {
        "person_rows": cur.execute("SELECT COUNT(*) FROM person").fetchone()[0],
        "presentation_rows": cur.execute("SELECT COUNT(*) FROM presentation").fetchone()[0],
        "event_rows": cur.execute("SELECT COUNT(*) FROM event").fetchone()[0],
    }
    conn.close()
    return summary


def youtube_video_total():
    csv_path = Path("analytics_output/youtube_playlist_summary.csv")
    if not csv_path.exists():
        return None
    total = 0
    for line in csv_path.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split(",")
        if len(parts) >= 3 and parts[2].strip().isdigit():
            total += int(parts[2].strip())
    return total or None


def patch_index_stats(data):
    summary = data.get("summary", {})
    total_scholars = summary.get("total_scholars", 0)
    total_presentations = summary.get("total_presentations", 0)
    unique_presentations = summary.get("unique_presentations", total_presentations)
    start_year = summary.get("start_year", 2004)
    end_year = summary.get("end_year", 2025)
    years_count = summary.get("years_covered") or (end_year - start_year + 1)
    overlap = summary.get("overlap_scholars", 0)
    recorded_presentations = sum(
        1 for talk in presentation_records_by_id(timeline_records(data)).values() if talk.get("videos")
    )
    classification_path = Path("article/hypothesis_output/expanded_classification_summary.json")
    classification = json.loads(classification_path.read_text(encoding="utf-8")) if classification_path.exists() else {}
    scale = classification.get("gumilyov_scale", {})
    g1_count = int(scale.get("1", 0) or 0)
    appendix = {
        row.get("key", ""): row.get("value", "")
        for row in load_csv_rows("article/hypothesis_output/appendix_g_summary.csv")
    }
    expected_overlap = float(appendix.get("H1_overlap_expected_mean", 0) or 0)
    classified_rows = load_csv_rows("analytics_output/expanded_classification_deepseek.csv")
    periods = defaultdict(Counter)
    for row in classified_rows:
        periods[row.get("series", "")][row.get("period_l2", "")] += 1
    z_period_total = sum(periods["Zograf Readings"].values()) or 1
    r_period_total = sum(periods["Roerich Readings"].values()) or 1
    z_classical_medieval = round(
        100 * (periods["Zograf Readings"]["classical"] + periods["Zograf Readings"]["medieval"]) / z_period_total, 1
    )
    r_classical_medieval = round(
        100 * (periods["Roerich Readings"]["classical"] + periods["Roerich Readings"]["medieval"]) / r_period_total, 1
    )

    conn = sqlite3.connect(DB_PATH)
    series_max = dict(conn.execute("SELECT event_series_id, MAX(year) FROM event GROUP BY event_series_id").fetchall())
    conn.close()
    zograf_end = series_max.get(1, end_year)
    roerich_end = series_max.get(2, end_year)

    path = Path("index.html")
    html = path.read_text(encoding="utf-8")
    js_path = Path("assets/dashboard.js")
    js_content = js_path.read_text(encoding="utf-8") if js_path.exists() else ""

    def replace_stat(text, stat_id, value):
        return re.sub(
            rf'(<div class="stat-num gradient-text" id="{stat_id}">)\d+(</div>)',
            rf'\g<1>{value}\g<2>',
            text,
            count=1,
        )

    html = replace_stat(html, "stat-scholars-count", total_scholars)
    html = replace_stat(html, "stat-talks-count", total_presentations)
    html = replace_stat(html, "stat-years-count", years_count)
    html = replace_stat(html, "stat-overlap-count", overlap)
    html = replace_stat(html, "stat-youtube-count", recorded_presentations)

    talks_ru_desc = f"{total_presentations} участий в {unique_presentations} уникальных докладах"
    talks_en_desc = f"{total_presentations} participations across {unique_presentations} unique talks"
    corpus_pause_ru = (
        f"В корпусе: {total_scholars} ученых, {unique_presentations} уникальных докладов "
        f"и {total_presentations} авторских участий."
    )
    corpus_pause_en = (
        f"The corpus includes {total_scholars} scholars, {unique_presentations:,} unique talks, "
        f"and {total_presentations:,} author participations."
    )
    html = re.sub(
        r'(<div class="stat-label" id="stat-talks-label">)[^<]+(</div>)',
        r'\g<1>Авторские участия\g<2>',
        html,
        count=1,
    )
    html = re.sub(
        r'(<div class="stat-desc" id="stat-talks-desc">)[^<]+(</div>)',
        rf'\g<1>{talks_ru_desc}\g<2>',
        html,
        count=1,
    )
    html = html.replace('statTalks: "Доклады и презентации"', 'statTalks: "Авторские участия"')
    if js_path.exists():
        js_content = re.sub(
            r'(ru:\s*\{.*?statTalksDesc:\s*")[^"]*(")',
            rf'\g<1>{talks_ru_desc}\g<2>',
            js_content,
            count=1,
            flags=re.DOTALL,
        )
    html = re.sub(
        r'(ru:\s*\{.*?statTalksDesc:\s*")[^"]*(")',
        rf'\g<1>{talks_ru_desc}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )
    html = html.replace('statTalks: "Presentations & Talks"', 'statTalks: "Author Participations"')
    if js_path.exists():
        js_content = re.sub(
            r'(en:\s*\{.*?statTalksDesc:\s*")[^"]*(")',
            rf'\g<1>{talks_en_desc}\g<2>',
            js_content,
            count=1,
            flags=re.DOTALL,
        )
    html = re.sub(
        r'(en:\s*\{.*?statTalksDesc:\s*")[^"]*(")',
        rf'\g<1>{talks_en_desc}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )
    html = re.sub(
        r'(<p class="findings-corpus-note" id="findings-corpus-note">)[^<]+(</p>)',
        rf'\g<1>{corpus_pause_ru}\g<2>',
        html,
        count=1,
    )
    if js_path.exists():
        js_content = re.sub(
            r'(ru:\s*\{.*?findingsCorpusNote:\s*")[^"]*(")',
            rf'\g<1>{corpus_pause_ru}\g<2>',
            js_content,
            count=1,
            flags=re.DOTALL,
        )
    html = re.sub(
        r'(ru:\s*\{.*?findingsCorpusNote:\s*")[^"]*(")',
        rf'\g<1>{corpus_pause_ru}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )
    if js_path.exists():
        js_content = re.sub(
            r'(en:\s*\{.*?findingsCorpusNote:\s*")[^"]*(")',
            rf'\g<1>{corpus_pause_en}\g<2>',
            js_content,
            count=1,
            flags=re.DOTALL,
        )
    html = re.sub(
        r'(en:\s*\{.*?findingsCorpusNote:\s*")[^"]*(")',
        rf'\g<1>{corpus_pause_en}\g<2>',
        html,
        count=1,
        flags=re.DOTALL,
    )
    insight_values = {
        "insight-overlap-metric": f"{overlap} / {expected_overlap:.1f}",
        "insight-theme-metric": f"{r_classical_medieval}% / {z_classical_medieval}%",
        "insight-micro-metric": f"{g1_count} / {unique_presentations}",
        "insight-video-metric": str(recorded_presentations),
    }
    for metric_id, value in insight_values.items():
        html = re.sub(
            rf'(<div class="insight-metric" id="{metric_id}">)[^<]+(</div>)',
            rf'\g<1>{value}\g<2>',
            html,
            count=1,
        )
    overlap_text_ru = f"{overlap} ученый выступал на обеих площадках при модельном ожидании {expected_overlap:.1f}."
    overlap_text_en = f"Only {overlap} scholars spoke at both venues, compared with a model expectation of {expected_overlap:.1f}."
    micro_text_ru = "В разметке преобладают доклады о конкретном тексте, авторе или источнике."
    micro_text_en = "The coding is dominated by talks on a specific text, author, or source."
    html = re.sub(r'(<div class="insight-text" id="insight-overlap-text">)[^<]+(</div>)', rf'\g<1>{overlap_text_ru}\g<2>', html, count=1)
    html = re.sub(r'(<div class="insight-text" id="insight-micro-text">)[^<]+(</div>)', rf'\g<1>{micro_text_ru}\g<2>', html, count=1)
    html = re.sub(r'(ru:\s*\{.*?insightOverlapText:\s*")[^"]*(")', rf'\g<1>{overlap_text_ru}\g<2>', html, count=1, flags=re.DOTALL)
    html = re.sub(r'(ru:\s*\{.*?insightMicroText:\s*")[^"]*(")', rf'\g<1>{micro_text_ru}\g<2>', html, count=1, flags=re.DOTALL)
    html = re.sub(r'(en:\s*\{.*?insightOverlapText:\s*")[^"]*(")', rf'\g<1>{overlap_text_en}\g<2>', html, count=1, flags=re.DOTALL)
    html = re.sub(r'(en:\s*\{.*?insightMicroText:\s*")[^"]*(")', rf'\g<1>{micro_text_en}\g<2>', html, count=1, flags=re.DOTALL)
    html = re.sub(
        r'(<div class="stat-label" id="stat-youtube-label">)[^<]+(</div>)',
        r'\g<1>Доклады с видео\g<2>',
        html,
        count=1,
    )
    html = re.sub(
        r'(<div class="stat-desc" id="stat-youtube-desc">)[^<]+(</div>)',
        r'\g<1>Записи, привязанные к докладам\g<2>',
        html,
        count=1,
    )
    html = html.replace('statYoutube: "Видеозаписи"', 'statYoutube: "Доклады с видео"')
    html = html.replace('statYoutubeDesc: "Зографские чтения 2023–2025 на YouTube"', 'statYoutubeDesc: "Сохранившиеся записи, привязанные к докладам"')
    html = html.replace('statYoutube: "Video Recordings"', 'statYoutube: "Talks with Recordings"')
    html = html.replace('statYoutubeDesc: "Zograf Readings 2023–2025 on YouTube"', 'statYoutubeDesc: "Surviving recordings attached to talks"')

    html = re.sub(
        r'(<div class="stat-desc" id="stat-years-desc">)Период с \d+ по \d+ годы(</div>)',
        rf'\g<1>Период с {start_year} по {end_year} годы\g<2>',
        html,
        count=1,
    )
    html = re.sub(
        r'(statYearsDesc:\s*")Период с \d+ по \d+ годы(")',
        rf'\g<1>Период с {start_year} по {end_year} годы\g<2>',
        html,
        count=1,
    )
    html = re.sub(
        r'(statYearsDesc:\s*")Covering \d+ through \d+(")',
        rf'\g<1>Covering {start_year} through {end_year}\g<2>',
        html,
        count=1,
    )

    html = re.sub(
        r'(«Зографские? чтени[яй]» \(2004[–-])\d{4}( гг\.\))',
        rf'\g<1>{zograf_end}\g<2>',
        html,
    )
    html = re.sub(
        r'(Zograf Readings \(2004[–-])\d{4}(\))',
        rf'\g<1>{zograf_end}\g<2>',
        html,
    )
    html = re.sub(
        r'(«Рериховских? чтени[яй]» \(2007[–-])\d{4}( гг\.\))',
        rf'\g<1>{roerich_end}\g<2>',
        html,
    )
    html = re.sub(
        r'(Roerich Readings \(2007[–-])\d{4}(\))',
        rf'\g<1>{roerich_end}\g<2>',
        html,
    )

    html = re.sub(
        r'\(2004[–-]\d{4}( гг\.)?\)',
        lambda m: f'(2004–{end_year}{" гг." if " гг." in m.group(0) else ""})',
        html,
    )

    path.write_text(html, encoding="utf-8", newline="\n")
    print(
        f"Patched index.html: scholars={total_scholars}, presentations={total_presentations}, "
        f"years={start_year}–{end_year} ({years_count}), overlap={overlap}, "
        f"Zograf {zograf_end}, Roerich {roerich_end}, recorded_presentations={recorded_presentations}"
    )


def generate_rss_feed(records):
    unique_records = list(presentation_records_by_id(records).values())
    unique_records.sort(key=lambda talk: (-int(talk.get("year") or 0), talk.get("title") or ""))
    
    items_xml = []
    from publication_helpers import clean_text, slugify
    import datetime as dt
    
    # We take the top 100 most recent presentations
    for talk in unique_records[:100]:
        title = clean_text(talk.get("title") or "Доклад")
        author = clean_text(talk.get("author") or "Неизвестный автор")
        year = int(talk.get("year") or 0)
        series = clean_text(talk.get("series_key") or talk.get("series") or "")
        pid = clean_text(talk.get("presentation_id") or "")
        
        fallback = pid.lower().replace("_", "-")
        slug = slugify(title, fallback=fallback)
        if len(slug) > 96:
            slug = slug[:96].strip("-") or fallback
            
        link = site_url(f"p/{slug}.html")
        desc = f"Доклад: {title}. Автор: {author}. Конференция: {series} ({year})."
        
        pub_date = dt.datetime(year, 1, 1, 12, 0).strftime("%a, %d %b %Y %H:%M:%S +0000") if year else ""
        
        item = [
            "    <item>",
            f"      <title>{esc(title)}</title>",
            f"      <link>{esc(link)}</link>",
            f"      <description>{esc(desc)}</description>",
            f"      <guid>{esc(link)}</guid>",
        ]
        if pub_date:
            item.append(f"      <pubDate>{pub_date}</pubDate>")
        item.append("    </item>")
        
        items_xml.append("\n".join(item))
        
    rss = [
        '<?xml version="1.0" encoding="UTF-8" ?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        '  <channel>',
        f'    <title>{esc(SITE_NAME)}</title>',
        f'    <link>{site_url("")}</link>',
        '    <description>Архив российских индологических конференций и публикаций</description>',
        f'    <atom:link href="{site_url("feed.xml")}" rel="self" type="application/rss+xml" />',
        '    <language>ru</language>',
    ]
    rss.extend(items_xml)
    rss.append('  </channel>')
    rss.append('</rss>')
    
    write_text("feed.xml", "\n".join(rss) + "\n")


def main():
    ensure_dirs()
    ensure_authority_file()
    authority = load_authority_overrides()
    data = load_site_data("site_data.json")
    records = timeline_records(data)
    attach_meso_codes(records)
    initialize_presentation_slugs(records)
    data.setdefault("summary", {}).update(fetch_db_summary())

    generate_home_assets(data)
    generate_search(data, records)
    generate_keyword_stats_page(records)
    generate_keyword_visualisations_page(records)
    generate_gender_page()
    generate_theme_evolution_page()
    generate_mobility_page()
    generate_voting_page(records)
    generate_known_relationships_page(data)
    generate_registry_page(data)
    authority_stats = generate_authority_coverage(data, authority)
    generate_provenance_sidecars(data, authority, records)
    generate_download_page(data)
    generate_data_quality_page(data, authority_stats)
    generate_404_page()
    generate_english_landing(data)
    generate_findings_page(data, records)
    generate_visualisations_page(data, records)
    generate_generations_page(data)
    generate_collaboration_page(data)
    generate_nlp_page(data, records)
    generate_classification_criteria_page(records)
    generate_section_pages(data)
    generate_sociology_page()
    generate_gatekeeping_page()
    generate_gumilyov_pages(data, records)
    generate_video_pages(data, records)
    generate_presentation_pages(records)
    generate_conference_pages(data, records)
    generate_theme_pages(data, records)
    generate_legacy_theme_redirects()
    generate_topic_pages(records)
    generate_meso_pages(data, records)
    theme_queue_size = generate_theme_review_queue(records)
    generate_city_pages(data, records, authority)
    generate_institution_pages(data, records, authority)
    generate_publication_docs(data)
    generate_rss_feed(records)
    generate_sitemap(data, records)
    patch_index_stats(data)
    manifest_count = generate_publication_file_manifest()
    print(f"Generated publication pages, sitemap, robots, search index, citation files, and preview assets. Theme review queue: {theme_queue_size} items. File manifest: {manifest_count} files.")


if __name__ == "__main__":
    main()
