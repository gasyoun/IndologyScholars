# CLAUDE.md

`IndologyScholars`: open navigation archive of two Russian Indology forums — Зографские чтения (St Petersburg) and Рериховские чтения (Moscow). Live: [gasyoun.github.io/IndologyScholars](https://gasyoun.github.io/IndologyScholars/).

## Pointers

- Org conventions: [`../CLAUDE.md`](https://github.com/gasyoun/github-spine/blob/main/CLAUDE.md) · Encodings/corpus: [Sanskrit context primer](https://github.com/gasyoun/github-spine/blob/main/SANSKRIT_CONTEXT_PRIMER.md)
- Engineering: [docs/development-en.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/development-en.md) ([RU](https://github.com/gasyoun/IndologyScholars/blob/main/docs/development.md)) · User-facing RU: [README.md](https://github.com/gasyoun/IndologyScholars/blob/main/README.md)
- Gotchas & danger facts: [Uprava/FINDINGS.md](https://github.com/gasyoun/Uprava/blob/main/FINDINGS.md) · [SanskritLexicography/FINDINGS.md](https://github.com/gasyoun/SanskritLexicography/blob/master/FINDINGS.md) · [Uprava DANGER_FACTS.md](https://github.com/gasyoun/Uprava/blob/main/DANGER_FACTS.md) · [AGENTS.md](https://github.com/gasyoun/IndologyScholars/blob/main/AGENTS.md)
- Memory store: [`.claude/projects/IndologyScholars/memory/`](https://github.com/gasyoun/IndologyScholars/tree/main/.claude/projects/IndologyScholars/memory) (index in `MEMORY.md`).

## Commands

```bash
make all
python validate_publication.py
python -m pytest
python scripts/publish_safety_gate.py   # required before any Pages upload
python tools/freeze_article_data.py     # freeze DOI snapshot -> article/snapshots/
```

## Irreducible Domain Hazards

- **Derived artifacts (do not hand-edit):** `conferences.db`, `site_data.json`, `search-index.json`, `analytics_output/`, generated trees (`s/`, `p/`, `conferences/`, `themes/`, `cities/`, `institutions/`, `generations/`, `findings/`), `known-relationships.html`, `voting.html`, `findings/gender.html`, `findings/mobility.html`. Edit source or generator and rebuild. Never hand-patch `article/snapshots/` or publish from `scratch/`.
- **Uncertainty:** a continued open affiliation is `(?)`; an unvalidated classification is never published as `L2`.
- **Birth years:** source of truth is `pipeline/biography.py` → `BIOGRAPHICAL_DATA` (keyed by `normalized_key`). Never treat `UPDATE person SET birth_year` as durable — rebuild reseeds `person`.
- **Historical figures** (`person_kind=historical` from `curation/historical_persons.csv`) must **not** mix into published speaker counts.
- **Sibling subsystems** not produced by `generate_publication_pages.py`: `nagari/`, `vk-ors/`, and `gasyoun/IndologyArchiveAtlas` (this repo only fetches a small feed and redirects `/IndologyArchive/`).

_Dr. Mārcis Gasūns_
