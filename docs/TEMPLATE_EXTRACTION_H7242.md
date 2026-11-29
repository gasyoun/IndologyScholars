# H7242 — Template extraction: slices 1–2 (visualisations, collaboration, generations, how-to-cite)

_Part of the H7242 program (extract inline HTML from `generate_publication_pages.py` into Jinja2 templates). Slices 1 and 2 are landed; the full DoD (file <3k LOC) remains open._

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