# H7242 — Template extraction: slices 1–3 (visualisations, collaboration, generations, how-to-cite, fourteen more bodies)

_Created: 29-11-2026 · Last updated: 29-11-2026_

_Dr. Mārcis Gasūns_

_Part of the H7242 program (extract inline HTML from `generate_publication_pages.py` into Jinja2 templates). Slices 1–3 are landed; the full DoD (file <3k LOC) remains open — see «Where the DoD stands» at the end._

## What moved

| Before | After |
| --- | --- |
| `generate_visualisations_page()` contains a **970-line f-string** (lines 7366–8335, 38 interpolations) holding the page body skeleton (HTML + embedded JS for the interactive atlas) | `templates/visualisations_body.html` — the same skeleton as a Jinja2 template, verbatim |

`generate_publication_pages.py`: **16,553 → 15,625 LOC** (`generate_visualisations_page()` 5,102 → ~4,130 lines).
`generate_publication_docs`, `generate_findings_page`, `generate_nlp_page` and the remaining inline HTML are still open for later slices.

## Mechanism (byte-identical by construction)

- Each `{expr}` interpolation is precomputed in place into a `ctx` dict (`"v000": (expr), …`, same evaluation order as the f-string) and rendered as `{{ vNNN|safe }}` — f-strings insert raw, so no additional escaping is introduced.
- Literal `{{`, `{%`, `{#` sequences inside template text are wrapped in `{% raw %}` blocks.
- Rendered through the existing `_JINJA_ENV` (no trimming flags set, so text passes through byte-exact).
- Data assembly (CSV/sqlite/analytics → `vis*` locals) is untouched and stays Python.

## Proof

Same input, same data, before (origin/main generator) vs after (this tree):

```
PYTHONHASHSEED=0 python generate_publication_pages.py     # twice on origin/main: golden hashes equal
PYTHONHASHSEED=0 python generate_publication_pages.py     # on this tree
python compare.py  # sha256 over all 12 files touched by a run
```

Result: **12/12 generated files byte-identical** (incl. `findings/visualisations.html` and both publication-file manifests).

## Slice 2 (29-11-2026): three more page bodies

| Before | After |
| --- | --- |
| `generate_collaboration_page()` — a **249-line f-string** (3 interpolations: `bars_markup`, `svg_bipartite`, `leader_table_markup`) | `templates/collaboration_body.html` |
| `generate_generations_page()` — a **224-line f-string** (11 interpolations, among them `len(scholars)`, two `''.join(…)` calls and three `{era_N_pct:f'.1f'}` specs) | `templates/generations_body.html` |
| `generate_publication_docs()` — the **144-line f-string** of the «how-to-cite» document (3 interpolations: `esc(SITE_NAME)`, `BUILD_DATE`, `SITE_URL`) | `templates/how_to_cite_body.html` |

`generate_publication_pages.py`: **15,624 → 15,023 LOC** (−601). Same mechanism as slice 1; two details worth keeping:

- an interpolation with a format spec is precomputed as the call an f-string itself makes — `format(era_1_pct, ".1f")` — not re-formatted inside the template;
- the literal text is taken from the parsed f-string (AST), never retyped, and the conversion refuses outright when the text contains `{{`, `}}`, `{%` or `{#` (none of the three bodies does), ends with a newline, or carries a CR.

**Gate note.** The pre-commit `token-size-gate` (20,000 B per staged file) refused every commit that stages the generator — 875 KB, shrinking or not. MG ruled on 29-11-2026 (GTD YXT): an exact-path entry in `.token-gate-ignore` for the duration of this program; it retires when the file is under 3k LOC.

**Proof.** Same input and data, `PYTHONHASHSEED=0`, on one machine: three runs of the origin/main generator (`813191a729ed`) give identical hashes, then two runs of this tree —

```
PYTHONHASHSEED=0 python generate_publication_pages.py   # restore the tree, run, hash every file the run touched — ×3 on origin/main, ×2 on this tree
cmp golden.hashes changed.hashes
```

Result: **1,582/1,582 files a run writes, sha256-identical** (`cmp`: 0 lines differ; the set of touched files is the same). The comparison covers every file a run writes, not a hand-picked dozen. Two facts recorded so the next slice does not chase phantoms: on this machine a run touches 1,582 tracked files relative to `HEAD` (the committed artifacts are older than the local data — runs are compared with each other, never with the committed files), and the first run in a fresh clone is not yet comparable — warm it up once.

**Self-check that paid off.** The first conversion numbered the placeholders from `v001` against ctx keys from `v000`; three pages came out with shifted values, and the proof caught it before anything was saved.

## ⚠ Pre-existing non-determinism (new finding for the full DoD)

`findings/visualisations.html` is NOT reproducible across plain runs of the *unmodified* generator: two runs on origin/main yield different ARC_DATA edge ordering (sha256 `37d3edc4…` vs `32bc5088…`), caused by set/dict iteration under Python hash randomization. The byte-identical contract for future slices must therefore pin `PYTHONHASHSEED=0` (as done here), or the arc-data producer must sort its edges. Recorded so the DoD check doesn't chase phantom diffs.

## Slice 3 (29-11-2026): fourteen page bodies, moved by a tool

Slices 1–2 converted by hand. From this slice on the conversion is a committed tool, `tools/fstring_to_template.py`: it takes the literal text from the parsed f-string, emits `{{ vNNN|safe }}` per interpolation, and rewrites the f-string in place as `_JINJA_ENV.get_template(…).render(v000=(…), …)`. It refuses (exit 2, nothing written) a text that contains `{{`, `}}`, `{%` or `{#`, carries a CR, or ends with a newline, and an interpolation whose format spec is itself dynamic (`{x:{w}}`). `tests/test_fstring_to_template.py` renders each converted form next to the original f-string.

Every f-string of **40 lines or more** in the generator moved — fourteen; none is left:

| Template | Function | Output page(s) | f-string LOC | Interpolations |
| --- | --- | --- | --- | --- |
| `voting_body.html` | `generate_voting_page` | `voting.html` | 348 | 5 |
| `cities_index_body.html` | `generate_city_pages` | `cities/index.html` | 165 | 2 |
| `themes_index_body.html` | `generate_theme_pages` | `themes/index.html` | 147 | 3 |
| `keyword_visualisations_body.html` | `generate_keyword_visualisations_page` | `keywords/visualisations.html` | 131 | 3 |
| `findings_body.html` | `generate_findings_page` | `findings/index.html` | 115 | 21 |
| `gatekeeping_body.html` | `generate_gatekeeping_page` | `gatekeeping.html` | 105 | 1 |
| `keyword_stats_body.html` | `generate_keyword_stats_page` | `keywords/index.html` | 102 | 7 |
| `known_relationships_body.html` | `generate_known_relationships_page` | `known-relationships.html` | 97 | 1 |
| `gatekeeping_en_body.html` | `generate_gatekeeping_page` | `gatekeeping-en.html` | 92 | 1 |
| `sociology_body.html` | `generate_sociology_page` | `sociology.html` | 73 | 6 |
| `registry_body.html` | `generate_registry_page` | `indologists.html` | 60 | 6 |
| `sociology_en_body.html` | `generate_sociology_page` | `sociology-en.html` | 53 | 6 |
| `classification_criteria_body.html` | `generate_classification_criteria_page` | `classification-criteria.html` | 52 | 5 |
| `section_body.html` | `generate_section_pages` | `indologiya-v-rossii.html`, `sanskritologiya-v-rossii.html` | 46 | 10 |

`generate_publication_pages.py`: **15,023 → 13,570 LOC** (−1,453: 1,586 lines of f-string out, 133 lines of render calls in). `templates/`: 7 → 21 files, 1,900 → 3,472 lines. Functions 165 → 165; names, signatures, the CLI and the public API are unchanged — only the fourteen function bodies touched. Longest functions before → after:

| Function | Before | After |
| --- | --- | --- |
| `generate_visualisations_page` | 4,173 | 4,173 |
| `generate_publication_docs` | 1,317 | 1,317 |
| `generate_findings_page` | 923 | 833 |
| `generate_voting_page` | 387 | 48 |
| `generate_gatekeeping_page` | 228 | 41 |
| `generate_known_relationships_page` | 135 | 43 |

**Proof — the whole generated tree.** On this branch a run changes only 11 generated files relative to `HEAD` (the committed artifacts are current), so hashing only the files that differ from `HEAD` would cover 11 files. Each run is instead hashed over the generator's own output enumeration — `generated_manifest_paths()`: 34 root files + 18 generated directories = **4,345 files** — sha256 over the bytes, by `tools/publication_tree_hashes.py`:

```
# one worktree, one machine, Python 3.13.15, Jinja2 3.1.6, PYTHONHASHSEED=0
warm-up run                                          # discarded — see below
×3: restore tree, run the origin/main generator, hash  -> golden-1..3.txt   (generator sha256 59768d3c…)
×3: restore tree, run this tree,                hash  -> changed-1..3.txt   (generator sha256 498528c2…)
cmp golden-1.txt changed-N.txt
```

Result:

- golden-1 = golden-2 = golden-3 — the reference generator is reproducible under `PYTHONHASHSEED=0`;
- **changed-1 = changed-2 = changed-3 = golden-1: 4,345 / 4,345 files sha256-identical**, three runs over.

**Negative control.** A marker appended to all fourteen templates, one run: **exactly 15 files differ** — the fifteen output pages of the table, one per template (`section_body.html` drives two) — and nothing else. The instrument sees a one-byte change in every page the templates render, and no other file depends on them.

**The tool reproduces the commit.** Run again from the `origin/main` generator, the committed `tools/fstring_to_template.py` gives a generator and fourteen templates byte-identical to the committed ones.

**Tests.** `python -m pytest`: 497 passed, 13 skipped. `python -m unittest discover -s tests`: 74 tests, OK.

Two measurement facts, added to the two recorded in slice 2:

- the first run in a fresh worktree differs from the next ones in three files — `analytics_output/publication_file_manifest.csv`, `analytics_output/publication_file_manifest.json`, `download-data.html`; discard the warm-up run;
- `prepare_pages_artifact.py` is committed with CRLF bytes under `* text=auto eol=lf` (`git ls-files --eol` → `i/crlf w/crlf`), so it shows as modified in every fresh checkout. Not touched by this programme and not part of any comparison.

### Where the DoD stands

The DoD is `<3k LOC`. Three levers, in order of how mechanical they are:

1. **Long f-strings — done.** 14 → 0 of 40 lines or more. The 529 f-strings that remain hold 763 lines in total.
2. **Plain string constants — next.** 15 string constants of 40 lines or more hold **4,154 lines** of static HTML/JS/CSS with no interpolation: a 1,029-line block in `generate_publication_docs`, eight in `generate_visualisations_page` (968, 319, 225, 224, 189, 183, 113, 105), a 286-line block in `generate_nlp_page`, two in `generate_findings_page` (206, 134). This is template text too, but most of these blocks end with a newline and some may carry `{{` in embedded JS: the tool needs a trailing-newline rule and `{% raw %}` blocks before it can take them. Ceiling of template work after that: about 9.4k LOC.
3. **Data assembly — the rest.** `generate_visualisations_page()` alone is 4,173 lines and only 31 of them are inside an f-string; the remainder is Python that reads the analytics output and builds SVG/HTML row by row. Reaching `<3k LOC` means moving that Python into modules — code motion under the same hash proof, not template extraction.

Whether the DoD stays `<3k LOC` (module split, lever 3) or is restated as «no page body in the generator» (met at the end of lever 2) is a ruling for MG; nothing here presumes it.
