# ROADMAP — IndologyScholars

_Created: 27-05-2026 · Last updated: 24-09-2026_

> **TRUTH-PASS 24-09-2026 (H5392, OxAlpha `glm-5.3-flash`): REFRESHED, not archive.**
> Verdict pass per [21-09 grill](https://github.com/gasyoun/Uprava/blob/main/docs/GRILL_ROADMAP_CLOSEOUT_OXALPHA_MASS_MINT_21-09-2026.md) Phase 2 (2, 9, 10): найдена незаведённая
> agent-работа (публикационная конверсия, ВАК-прогон, spinout Фаза 2, наукометрия,
> международная версия ППВ, видеоархив, расширение корпуса) — roadmap остаётся живым.
> Все открытые пункты переписаны как gated checkboxes; каждая human-виза заведена
> строкой **IS-1…IS-6 (24-09-2026)** в [GTD_NEXT_ACTIONS.md](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md).
> Полная таблица item → evidence → verdict — в verdict-PR IndologyScholars.
> Секции с ✅ ниже — историческая запись shipped-работы.

> Integrated roadmap across data/DB, generated site, the ППВ article, and the
> `philology-research-agents` module. Three horizons: **Now / Next / Later**.
> Составлено 2026-05-27, обновлено 2026-07-23. Текущий статус — **ППВ подан;
> A26 deposit-ready; ростер влит; human gates: Zenodo DOI, OpenAlex review, IRR;
> Phase-5 enrichment на clean-egress.**
>
> Это живой документ. Пункты уровня **Now** заведены как GitHub issues
> (`gh issue list --label roadmap`); Next/Later описаны здесь и поднимаются в issues по
> мере приближения.

**TL;DR (EN).** ППВ article submitted. Roster merge **shipped** (94 non-participants
+ participant linker). OpenAlex queue: **181 persons / 496 candidate rows**
(`todo`). English **data paper** (`article/data_paper_draft.md`) is
**deposited on Zenodo** (concept DOI `10.5281/zenodo.21360652`,
[PR #281](https://github.com/gasyoun/IndologyScholars/pull/281) merged); remaining
human steps: Brill RDJ submission (+ deferred human IRR).
Siblings: `nagari/`, `vk-ors/`; INDOLOGY atlas spun out to
[`IndologyArchiveAtlas`](https://github.com/gasyoun/IndologyArchiveAtlas).
Long-range: video-archive, agents module spinout, international ППВ translation.

**Актуальный корпус (2026-07-23):** 268 учёных · 1362 уникальных доклада ·
1388 авторских участий · 2004–2026 · 41 перекрёстной когорты · 163 только
Зографских · 64 только Рериховских · +26 historical (вне счётчика докладчиков).

---

## Обозначения

- 🅰️ статья ППВ · 🅳 данные/БД · 🅼 модуль агентов · 🅢 сайт · 🅜 методология
- Статус: ⬜ не начато · 🟡 в работе · ✅ сделано · ⚠️ риск/блокер

---

## NOW — активный спринт: сбор русскоязычных индологов + контроль авторитетов

Приоритет выбран редактором: **расширение ростера русскоязычных индологов**
(подпроект `scratch/`) с параллельной привязкой к международным
идентификаторам.

A. 🅳 🟡 **Ростер русскоязычных индологов → слияние в корпус (merge shipped; Phase-5 open).**
   **Решение принято и реализовано:** участники связаны с профилями,
   **неучастники** — отдельной страницей-реестром.
   - ✅ Дизайн слияния: `docs/roster-merge-design.md`
   - ✅ Реализовано: `curation/non_participant_indologists.csv` (94), линкер участников, страница `indologists.html`, тесты, build+validate зелёные
   - ✅ Исторический слой: 26 `person_kind=historical` (H484)
   - ✅ Runbook Phase 5: `docs/ru-enrichment-runbook.md`
   - [ ] Phase 5 прогон (clean-egress / .ru): Q-ID/годы жизни → `candidate`→`verified` — **human gate (IS-3)**, сессия редактора изнутри .ru: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - [ ] P0 `wikidata_enrich.py` / `expand_wikipedia_indologists.py` / Playwright institutions (где сеть доступна) — **human gate (IS-3)**, тот же clean-egress прогон: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - [ ] P1 Ручной добор имперского периода (~15 имён) — **human gate (IS-3)**, ручной шаг того же прогона: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - [ ] P2 Постсоветские республики через en.wiki нац-категории + мост — **human gate (IS-3)**, clean-egress: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
B. 🅳 🟡 **Контроль авторитетов (OpenAlex → Wikidata/ORCID).**
   - ✅ OpenAlex-очередь: **181** персон / **496** строк-кандидатов (`analytics_output/openalex_author_candidates.csv`; все `todo` на 2026-07-23)
   - [ ] Ручная сверка 181 персон (статус `todo` → `confirmed`) — **human gate (IS-1)**: [MG @DO 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - [ ] Инъекция при `relevance_score ≥ 0.8` (порог подтверждён), `confidence='candidate'` — **гейт IS-2**, после сверки IS-1: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - ✅ Исправлены Q-ID в `generate_wikidata_batch.py`: P106 → `Q18524037`, P101 → `Q625510`, удалён фиктивный `Q126692818`, источник как референс `S854`
   - [ ] Отправить Wikidata-батч **только после** полной сверки OpenAlex-кандидатов — **гейт IS-2**, после сверки IS-1: [MG @WAITING 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - Руководство: `docs/wikidata-guide.md`
C. 🅳🅜 🟡 **Англоязычный data paper (A26).**
   - ✅ Черновик `article/data_paper_draft.md` — **единоличное авторство (Gasūns)**, инструменты в acknowledgements
   - ✅ Deposit-ready снимок `article/snapshots/2026-07-17/` + `article/zenodo_metadata.json` (H1072); number gate hardened (H1467)
   - [x] **DOI на Zenodo** — **shipped**: concept `10.5281/zenodo.21360652` + version `10.5281/zenodo.21847873` в [CITATION.cff](CITATION.cff) ([PR #281](https://github.com/gasyoun/IndologyScholars/pull/281) merged)
   - [ ] Подача в **Research Data Journal for the Humanities and Social Sciences (Brill)** — **human gate (IS-4)**: [MG @DO 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
   - [ ] Human inter-rater agreement (`tools/compute_interrater_agreement.py`) — **human gate (IS-5)**, отложено: [MG @WAITING, пересмотр 31-12-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
D. 🅜 ✅ **Runbook для .ru-шагов.** `docs/ru-enrichment-runbook.md` — пошагово:
   Wikidata годы жизни, ru-инфобоксы, Playwright-скрапинг институтов, OpenAlex,
   идемпотентный re-seed реестра, rebuild/validate/commit. Прогон — за редактором
   изнутри .ru / clean-egress.

---

## ✅ ЗАВЕРШЕНО — ППВ: подан

Категория подачи — **«статья» (≤ 40 000 знаков)**. Версия
`article/ppv_submission_article.md` — **35 195 знаков**.

1. 🅰️ ✅ **Ссылочный аппарат ППВ.** 5 внутритекстовых ссылок `(Автор Год)`, «Литература»
   в формате `Автор Год –`, латинский References.
2. 🅰️ ✅ **Аннотации и ключевые слова.** RU 982 зн., EN 993 зн., keywords 8 RU + 8 EN.
3. 🅰️ ✅ **Метаданные автора.** ФИО полностью, степень, должность, адрес с индексом,
   e-mail, ORCID — RU и EN.
4. 🅰️ ✅ **Обезличивание.** `ppv_submission_article_anonymous.md` пересобрана,
   `check_anonymity.py` passed, числа синхронизированы.
5. 🅰️🅳 ✅ **Пересборка БД и сверка чисел.** БД пересобрана, `check_ppv_numbers.py` → 0 drifts.
6. 🅰️🅜 ✅ **Pre-submission gate.** `validate_publication.py` passed, `pytest` 40/40,
   иллюстрации 300 dpi, cover letter обновлён.

**Результат:** статья, обезличенная копия, DOCX, иллюстрации, cover letter — всё готово.

---

## NEXT — после подачи (≈1–3 месяца): углубление

7. 🅳🅜 🟡 **Генеалогия и сети (заявленный «top track»).**
   - ✅ 20 teacher-student edges в `network_data.json` + пресет «Генеалогия» в networks.html
   - ✅ `tools/city_trajectory_audit.py` — 719 city-меток, 165 сопоставлено с институцией (22.9%)
   - ✅ Связать траектории с профилями учёных на сайте (`city_trajectory` timeline + coverage bar on scholar pages)
8. 🅳 🟡 **Покрытие и качество данных.**
   - ✅ Баг соавторов исправлен (`presentation_person_exclusions.csv`)
   - ✅ Bengal taxonomy избыточность устранена
   - ✅ `tools/scrape_birth_years.py` + `tools/apply_birth_years.py` — скрапер дат
   - [ ] Учёные без дат рождения — **unminted agent work** (в `site_data.json` на 02-12-2026 было 42; 2 патр. опечатки `Т. В. Елизаренкова` и `Н. А. Александрова` сведены в `curation/person_aliases.csv`, `Р. Б. Рыбаков` (1938–2019) и `Н. Ю. Чехонадская` (1972) добавлены в `BIOGRAPHICAL_DATA`, осталось 38; `audit_person_identity.py` подключён к `guardrails` в `Makefile` и CI)
   - ✅ Фильтрация мусорных ключевых слов (`keyword_filtering.py` + keywords pages; stoplist extended 2026-07-23)
9. 🅳🅜 ⬜ **Публикационная конверсия.** Какие доклады стали статьями/сборниками. — **unminted agent work** (в реестре H### нет, 24-09-2026)
10. 🅼 🟡 **Перечень ВАК.**
    - ✅ `tools/vak_parser.py` — парсер Excel в CSV + генератор `editors/*.md`
    - [ ] Загрузить актуальный .xlsx с сайта ВАК и прогнать — **unminted agent work** (парсер shipped; проба 02-12-2026: `vak.minobrnauki.gov.ru` timeout с automation-хоста, нужен `.ru` egress; PDF-версия `perechen_2026.pdf` уже распарсена)
11. 🅼 ✅ **Зрелость модуля агентов.**
    - ✅ `philology-research-agents/SPINOUT_PLAN.md` — 3-фазный план выноса
    - ✅ Python-оркестратор (`orchestrator.py`: Anthropic / OpenModel / DeepSeek) + offline + anti-fabrication tests
    - ✅ Фаза 2: вынесено в [`gasyoun/philology-research-agents`](https://github.com/gasyoun/philology-research-agents) (02-12-2026, `git filter-repo` + MIT `LICENSE` + CI `test.yml`; = LATER-17)
12. 🅢 🟡 **Сайт/UX.**
    - ✅ `positionTooltip()` — tooltip clamp на всех визуализациях
    - ✅ Клик по городу на карте → страница города
    - ✅ `.profile-facts` горизонтальная вёрстка (3 колонки)
    - ✅ «Соавторы (0)» скрыты (уже было)
    - ✅ «засвидетельствованный профиль» для 1 доклада (уже было)
    - [ ] Фильтр «выпускник Востфака» — **human gate (IS-6)**, ручная верификация alumni: [MG @DO 24-09-2026](https://github.com/gasyoun/Uprava/blob/main/GTD_NEXT_ACTIONS.md)
    - ✅ Страница ключевых слов (`keywords/index.html` + review + visualisations)
13. 🅳 ✅ **Качество данных.** Баг соавторов, Bengal taxonomy, связи в CSV — всё сделано.
14. 🅜 🟡 **Наукометрия и новые фичи.**
    - ✅ Caveat о программах + inline-ссылки на рисунки в статье
    - ✅ Расширенные подписи к иллюстрациям
    - [ ] Наукометрические расширения (eLIBRARY, OpenAlex, ORCID) — **unminted agent work** (OpenAlex-очередь живёт в NOW-B)

---

## VISUALISATION ROADMAP — что ещё можно добавить

Подробный рабочий список живёт в `article/visual.md`. Текущий набор визуализаций
на `findings/visualisations.html` — 9 интерактивных SVG/карт (VIS_001–VIS_010).

---

## LATER — стратегическое (6–12 месяцев)

15. 🅜 **Видеоархив и цифровая доступность.** — **unminted prose work** (LATER; реального триггера/даты в roadmap нет)
16. 🅳 🟡 **Воспроизводимость и открытые данные.** DOI на датасет — **Zenodo-депозиция shipped** (concept DOI `10.5281/zenodo.21360652`, [PR #281](https://github.com/gasyoun/IndologyScholars/pull/281)); осталась только подача в Research Data Journal (Brill) — **human gate IS-4** (см. NOW-C).
17. 🅼 ✅ **Вынос модуля агентов в отдельный репозиторий.** (План: `SPINOUT_PLAN.md`) — вынесено 02-12-2026 в [`gasyoun/philology-research-agents`](https://github.com/gasyoun/philology-research-agents) (= NEXT-11 Фаза 2)
18. 🅰️ **Международная версия статьи.** Исходник: `article/ppv_submission_article.md`.
    Целевой журнал: Indo-Iranian Journal (Brill) — профиль `editors/iij.md` готов.
    Задачи: (1) машинный перевод (DeepL/Claude), (2) адаптация References под
    Chicago author-date, (3) контекст для международной аудитории,
    (4) рецензия носителем. Оценка: ~1 неделя. Статус: отложено до подачи ППВ —
    **триггер сработал** (ППВ подан); **unminted agent work** (в реестре нет, 24-09-2026).
19. 🅳 **Расширение корпуса.** Другие индологические площадки. — **unminted prose work** (LATER; реального триггера/даты нет)

---

## Новые инструменты (2026-06-10)

| Инструмент | Назначение |
|------------|-----------|
| `scratch/enwiki_bridge.py` | en.wikipedia → ru-название + Wikidata Q-ID (RKN-устойчив) |
| `scratch/wikidata_enrich.py` | Q-ID → годы жизни (REST `Special:EntityData`) |
| `scratch/scrape_institutions_web.py` | Скрапер сайтов институтов (static→JSON:API→Playwright) |
| `scratch/openalex_author_candidates.py` + `resume_openalex.py` | Поиск кандидатов OpenAlex по ФИО |
| `tools/inject_openalex_matches.py` | Инъекция совпадений OpenAlex → `authority_ids.json` (candidate) |
| `tools/generate_wikidata_batch.py` | QuickStatements v2-батч (⚠️ исправить Q-ID до отправки) |
| `tools/freeze_article_data.py` | Замороженный снимок корпуса для DOI |
| `tools/build_interrater_sample.py` / `compute_interrater_agreement.py` | Inter-rater reliability |

### Инструменты предыдущего спринта (2026-06-02)

| Инструмент | Назначение |
|------------|-----------|
| `tools/city_trajectory_audit.py` | Аудит city→institution (719 меток, 22.9% matched) |
| `tools/vak_parser.py` | Парсер Excel-перечня ВАК → CSV + профили журналов |
| `tools/scrape_birth_years.py` | Скрапер дат рождения (Wikipedia, Dissercat, eLIBRARY) |
| `tools/apply_birth_years.py` | Применение найденных дат к БД |

## Сквозные принципы (из CLAUDE.md)

- `site_data.json` и сгенерированные HTML/CSV/JSON — **производные**; править генератор и
  пересобирать, не сами артефакты.
- Сохранять явную неопределённость: открытая аффилиация — `(?)`; невалидированная
  классификация не публикуется как `L2`.
- Перед публикацией: `python validate_publication.py` и `pytest`.

_Dr. Mārcis Gasūns_
