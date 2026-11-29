# H7242 — Template extraction: slices 1–4 (page bodies and static HTML/JS/CSS blocks out of the generator)

_Created: 29-11-2026 · Last updated: 29-11-2026_

_Dr. Mārcis Gasūns_

_Part of the H7242 program (extract inline HTML from `generate_publication_pages.py` into Jinja2 templates). Slices 1–4 are landed; the full DoD (file <3k LOC) remains open — see «Where the DoD stands» at the end._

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

**Proof — the generator's enumerated output (4,345 files; see the correction in slice 4).** On this branch a run changes only 11 generated files relative to `HEAD` (the committed artifacts are current), so hashing only the files that differ from `HEAD` would cover 11 files. Each run is instead hashed over the generator's own output enumeration — `generated_manifest_paths()`: 34 root files + 18 generated directories = **4,345 files** — sha256 over the bytes, by `tools/publication_tree_hashes.py`:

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

## Slice 4 (29-11-2026): fifteen static blocks, by the same tool

Slice 3 left every *f-string* of 40+ lines out of the generator; what remained were **plain string constants** — static HTML, JS and CSS with no interpolation. All fifteen of 40 lines or more moved (none is left), with `--const-at`: the constant becomes a template with no values and the call is `_JINJA_ENV.get_template(…).render()` on one line, valid anywhere an expression is. The tool refuses a docstring and checks that the source it replaces evaluates to exactly that constant (`ast.literal_eval`), so a wrong splice range cannot write.

| Template | Where it was | Lines | Output page |
| --- | --- | --- | --- |
| `search_body.html` | `generate_search` — `body` | 69 | `search.html` |
| `findings_style.html` | `generate_findings_page` — `findings_style` (CSS) | 134 | `findings/index.html` |
| `findings_scatter_js_tail.html` | `generate_findings_page` — second half of `scatter_js` | 206 | `findings/index.html` |
| `visualisations_style.html` | `generate_visualisations_page` — `findings_style` (CSS) | 189 | `findings/visualisations.html` |
| `visualisations_scatter_js_1.html` … `_6.html` | `generate_visualisations_page` — six chunks of `scatter_js`, cut where the data constants are spliced in | 183, 319, 113, 105, 224, 225 | `findings/visualisations.html` |
| `visualisations_gallery_js.html` | `generate_visualisations_page` — `gallery_js` | 968 | `findings/visualisations.html` |
| `nlp_body.html` | `generate_nlp_page` — `body` (its `{topic_cards}` placeholder is still filled by `str.replace` in Python) | 286 | `nlp/index.html` |
| `docs_body.html` | `generate_publication_docs` — `docs["docs.html"]` | 60 | `docs.html` |
| `hypotheses_body.html` | `generate_publication_docs` — `docs["hypotheses.html"]` | 1,029 | `hypotheses.html` |
| `known_limitations_body.html` | `generate_publication_docs` — `docs["known-limitations.html"]` | 44 | `known-limitations.html` |

`generate_publication_pages.py`: **13,570 → 9,431 LOC** (4,154 lines of literal out, 15 call lines in). `templates/`: 21 → 36 files, 3,472 → 7,611 lines. Functions 165 → 165; names, signatures, CLI and public API unchanged.

| Function | Before | After |
| --- | --- | --- |
| `generate_visualisations_page` | 4,173 | **1,855** |
| `generate_publication_docs` | 1,317 | 187 |
| `generate_findings_page` | 833 | 495 |
| `generate_nlp_page` | 453 | 168 |
| `generate_search` | 255 | 187 |

**Correction to slice 3, found by this slice's negative control.** `generated_manifest_paths()` is the generator's manifest, not the set of files a run writes: a marker in `nlp_body.html` changed `nlp/index.html`, and `nlp/index.html` (like `collaboration/index.html`) is enumerated by neither the root list nor the directory list. Slice 3 touched neither page and its negative control listed all fifteen of its pages, so its conclusion stands — but «the whole generated tree» was wider than its evidence. From this slice on `tools/publication_tree_hashes.py` hashes the **union** of the enumeration and every path `git ls-files -c -o --exclude-standard` lists.

**Proof — every file in the checkout.** One worktree, one machine, Python 3.13.15, Jinja2 3.1.6, `PYTHONHASHSEED=0`; 9,223 files per run on the reference tree (`c639529334`, generator sha256 `498528c2…`), 9,238 after (the fifteen new templates), three runs a side:

```
×3  restore tree, run the reference generator, hash  -> s4g2-1..3.txt
×3  restore tree, run this tree,                hash  -> s4c2-1..3.txt   (generator sha256 17da2a41…)
# the programme's own inputs are the only lines allowed to differ
diff <(grep -v -e '  generate_publication_pages.py$' -e '  templates/' -e '  tools/' s4g2-1.txt) \
     <(grep -v -e '  generate_publication_pages.py$' -e '  templates/' -e '  tools/' s4c2-N.txt)
```

Result: s4g2-1 = s4g2-2 = s4g2-3 and s4c2-1 = s4c2-2 = s4c2-3; unfiltered, exactly 18 lines differ between the sides — the generator, the fifteen templates, the two tools. **The other 9,220 files are sha256-identical, three runs over.** The first proof of this slice, run on the manifest enumeration alone, was also 4,345 / 4,345 identical — and would have missed `nlp/index.html`; the control below is what showed it.

**Negative control.** A marker appended to all fifteen templates, one run: **9 files differ** — the seven pages of the table (`nlp/index.html` included) and the two publication-file manifests, which record the pages' hashes. Nothing else.

**The tool reproduces the commit**: from the `origin/main` generator, the committed tool gives a generator and fifteen templates byte-identical to the committed ones.

**Tests.** `python -m pytest`: 501 passed, 13 skipped. `python -m unittest discover -s tests`: 74 tests, OK.

### Where the DoD stands

The DoD is `<3k LOC`. After four slices the generator is at 9,431 (16,553 when slice 1 started, 16,489 at the handoff's mint):

| Lever | State |
| --- | --- |
| f-strings of 40+ lines | **done** (slice 3): 14 → 0 |
| plain string constants of 40+ lines | **done** (slice 4): 15 → 0 |
| every remaining literal | 529 f-strings holding 763 lines in total, plus constants under 40 lines — at most a few hundred lines more |
| Python data assembly | the remaining ~9k lines: reads the analytics output and builds SVG/HTML row by row (`generate_visualisations_page` alone is 1,855) |

Template extraction is therefore within a few hundred lines of its ceiling (about 9k LOC). Reaching `<3k LOC` means moving the data-assembly Python into modules — code motion under the same hash proof, not template extraction. Whether the DoD stays `<3k LOC` (module split) or is restated as «no literal of 40+ lines in the generator» (met now) is a ruling for MG (GTD row `YQO`); nothing here presumes it.
