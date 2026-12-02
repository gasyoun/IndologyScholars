_Created: 15-08-2026 · Last updated: 05-09-2026_

# Разработка и воспроизводимость

[English version](https://github.com/gasyoun/IndologyScholars/blob/main/docs/development-en.md) | [Пользовательское описание](https://github.com/gasyoun/IndologyScholars/blob/main/README.md) | [Указатель документации](https://github.com/gasyoun/IndologyScholars/blob/main/docs/README.md)

Этот документ предназначен для разработчиков и кураторов данных
**IndologyScholars**. Пользовательская страница проекта намеренно не содержит
инструкций по сборке.

## Актуальный публичный снимок

Источник чисел для публикуемого сайта - объект `summary` в
`site_data.json`. На 2 декабря 2026 г. он содержит 274 профилей докладчиков,
1385 уникальных доклада, 1411 авторских участий и 41 событий за 23
программных года (2004-2026). Участников обеих серий - 43, только
Зографских чтений - 160, только Рериховских - 71. Отдельный исторический
просопографический слой (26 фигур, `person_kind = historical`) **не** входит
в счётчик докладчиков.

Исторические рукописи, отчеты и журналы изменений могут фиксировать более
ранние снимки и не должны использоваться вместо текущего `site_data.json`.

Спутники корпуса (не входят в основную сборочную цепочку конференций выше):

| Путь | Роль |
| --- | --- |
| [`nagari/`](https://github.com/gasyoun/IndologyScholars/tree/main/nagari) | Архив закрытой гуглгруппы + Pages-ретроспектива. |
| [`vk-ors/`](https://github.com/gasyoun/IndologyScholars/tree/main/vk-ors) | Экспорт VK-стены → SQLite+FTS5 + четыре слоя анализа. |
| [`sources/vigasin/`](https://github.com/gasyoun/IndologyScholars/tree/main/sources/vigasin) | Сырые полные тексты Вигасина (ещё не в генераторе страниц учёных). |
| [`gasyoun/IndologyArchiveAtlas`](https://github.com/gasyoun/IndologyArchiveAtlas) | Выделенный атлас INDOLOGY-L; здесь — feed + redirect. |

## Источники и производные файлы

Редактируемые источники и правила:

| Путь | Роль |
| --- | --- |
| `html_cache/` | Сохраненные программы конференций, первичный программный источник. |
| `zograf-roerich-db.md` | Ручные исходные сведения о сериях, событиях и местах. |
| `curation/` | Проверенные исправления и датированные траектории аффилиаций. Закрытые файлы H1899 (`community_person_links.csv`, `community_quotes.csv`) требуют полной записи в [`curation/rights_approvals.json`](https://github.com/gasyoun/IndologyScholars/blob/main/curation/rights_approvals.json); [`scripts/publish_safety_gate.py`](https://github.com/gasyoun/IndologyScholars/blob/main/scripts/publish_safety_gate.py) закрывается fail-closed до выгрузки Pages (H2578). |
| `authority_ids.json` | Проверенные внешние идентификаторы персон. |
| `analytics_output/classification_overrides.csv` | Редакционные решения по публичным примерам классификации. |
| `curation/teacher_student.csv` | Кураторские связи руководитель/ученик (issue #9, генеалогический трек). Схема и правила правок: `curation/teacher_student_schema.md`. |
| `curation/known_relationships.csv` | Кураторские межличностные и академические связи (супруги, руководители, коллеги) для интерпретации гейткипинга/социологии. |
| `curation/eastern_faculty_alumni.csv` | Таблица кураторской сверки и подтверждения выпускников Восточного факультета СПбГУ. |
| `assets/data/geography.json` | Ключевые слова городов и географические координаты для извлечения аффилиаций. |
| `tools/` | Поддерживаемые служебные инструменты для тестов, очередей курации или CI. |
| `scratch/` | Исторические эксперименты и журналы; новые локальные эксперименты должны оставаться неотслеживаемыми. |

Производные артефакты не правятся вручную: `conferences.db`,
`site_data.json`, `search-index.json`, `analytics_output/`, каталоги
`s/`, `p/`, `conferences/`, `themes/`, `cities/`,
`institutions/`, `generations/`, `findings/` и собранные информационные HTML-страницы (включая `known-relationships.html`, `gender.html`, `mobility.html` и `voting.html`).
Изменение их содержания выполняется в источнике или генераторе, после чего
артефакты пересобираются.

## Сборка

Требования: Python 3.11 либо совместимая версия Python 3 и зависимости из `requirements.txt`.

Если у вас установлен `make`, вы можете выполнить полную сборку, валидацию и упаковку одной командой:

```bash
make all
```

Иначе выполните последовательные шаги сборки вручную:

```bash
python -m pip install -r requirements.txt
python build_and_populate_db.py
python generate_analytics.py
python article/work_title_keywords.py
python tools/build_classification_reliability_sample.py
python extract_hypotheses.py
python generate_site_data.py
python generate_network_json.py
python generate_scholars_pages.py
python generate_publication_pages.py
python tools/build_scientometrics_guardrails.py
python tools/build_human_review_index.py
python generate_publication_pages.py
python validate_publication.py
python -m pytest
```

Для проверки сайта локально из корня репозитория:

```bash
python -m http.server 8000
```

После этого сайт открывается по адресу `http://localhost:8000/`.

`fetch_latest_programs.py` обращается к внешним источникам и применяется,
когда требуется загрузить новые официальные программы; он не нужен для
воспроизводимой пересборки уже сохраненного корпуса.

### Реестр научных гипотез

Проект поддерживает автоматическое обновление **Реестра научных гипотез** (`hypotheses.html`), содержащего ровно 35 гипотез о российской индологии (H1–H35).
- **Скрипт извлечения**: `extract_hypotheses.py` сканирует черновик научной статьи (`article/ppv_draft.md`) и сопутствующие артефакты, автоматически обнаруживая гипотезы по тегам `H1`–`H35` и записывая результат в `assets/data/hypotheses.json`.
- **Ручная курация**: После автоматического извлечения куратор может вручную скорректировать сгенерированные случайным образом метрики (Significance, Novelty, Unexpectedness и др.) непосредственно в `assets/data/hypotheses.json`.
- **Интерактивный интерфейс**: Страница `hypotheses.html` использует чистый ES-модульный JavaScript для фильтрации и отрисовки гипотез в современном glassmorphism-интерфейсе.

## Поток данных

```mermaid
flowchart TD
    A["html_cache/ и ручные источники"] --> B["build_and_populate_db.py"]
    B --> C["conferences.db"]
    C --> D["generate_analytics.py"]
    C --> N["article/work_title_keywords.py"]
    D --> N
    N --> E["generate_site_data.py"]
    E --> F["generate_network_json.py"]
    C --> G["generate_scholars_pages.py"]
    C --> H["generate_publication_pages.py"]
    D --> I["analytics_output/ и indology_scholars_analytics.md"]
    N --> O["presentation_tags.csv и лексические выгрузки"]
    E --> J["site_data.json"]
    F --> K["сетевые данные"]
    G --> L["s/"]
    H --> M["публичные HTML-страницы и поисковый индекс"]
    H --> P["findings/ (gender, mobility, data-quality)"]
```

## Аффилиации и классификация

Городская отметка из программы не преобразуется в институциональную
аффилиацию. Подтвержденная траектория с закрытым интервалом применяется лишь
внутри интервала. Открытая подтвержденная траектория может продолжаться после
пропуска в программе как вывод с явной пометой `(?)`, пока не обнаружена
конечная дата или новая институция.

Уровни аргументации `L1`-`L3` публикуются только после валидной разметки.
Отдельный строгий аудит повышенных уровней описан в
[classification-audit.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/classification-audit.md); английская версия -
[classification-audit-en.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/classification-audit-en.md).

### Внесетевые связи (Known Relationships)
Межличностные, академические или профессиональные связи участников, которые не выводятся напрямую из совместных докладов или сессий, фиксируются вручную в `curation/known_relationships.csv`. Эти связи (такие как научный руководитель-аспирант, супруги или бывшие коллеги) служат контекстом для гипотезы гейткипинга. Они отображаются на интерактивной странице `known-relationships.html` и регулируются редакционной политикой, описанной в `docs/sociology-gatekeeping-editorial-decisions-ru.md`.

### Верификация выпускников Восточного факультета
Сведения о выпускниках Восточного факультета СПбГУ (Факультета востоковедения / Восточного факультета ЛГУ) хранятся в `curation/eastern_faculty_alumni.csv`. Heuristic-кандидаты могут быть автоматически извлечены из метаданных сайта с помощью инструмента `tools/extract_eastern_faculty_alumni.py`. Само по себе упоминание СПбГУ в аффилиациях не является подтверждением факта выпуска и требует ручной кураторской сверки.

## Проверка и публикация

Перед публикацией следует выполнить `validate_publication.py` и модульные
тесты. Валидатор проверяет согласованность публичной сводки с базой,
стабильность идентификаторов, полноту обязательных страниц и метаданные
выгрузок.

Pre-push (после `git config core.hooksPath .githooks`): хук
[`.githooks/pre-push`](https://github.com/gasyoun/IndologyScholars/blob/main/.githooks/pre-push)
блокирует локальную базу behind / diverged / remote-advanced и новые CRLF-блобы
до отправки объектов. Молчаливый revert на уровне строк — предупреждение по
умолчанию. Операторские заметки:
[PRE_PUSH_STALE_BASE_OPERATOR.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/PRE_PUSH_STALE_BASE_OPERATOR.md).
Регрессия: `python -m pytest tests/test_pre_push_stale_base.py -q`.

Publish-safety (H2578): перед сборкой `_site` и `upload-pages-artifact` гейт
[`scripts/publish_safety_gate.py`](https://github.com/gasyoun/IndologyScholars/blob/main/scripts/publish_safety_gate.py)
проверяет четыре артефакта H1899. `.gitignore` и untracked — не одобрение.
Операторские заметки:
[PUBLISH_SAFETY_GATE_OPERATOR.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/PUBLISH_SAFETY_GATE_OPERATOR.md).
Регрессия: `python -m pytest tests/test_publish_safety_gate.py -q`.

Workflow `.github/workflows/rebuild_and_deploy.yml` выполняет загрузку новых
программ, полную сборку, валидацию и развертывание GitHub Pages по расписанию
20 июня и 20 декабря в 00:00 UTC, а также по ручному запуску.

Атлас архива рассылки INDOLOGY-L выделен в отдельный репозиторий
[`gasyoun/IndologyArchiveAtlas`](https://github.com/gasyoun/IndologyArchiveAtlas)
(H460, 19-07-2026) — свой ежемесячный `update_indology_archive.yml` и
публикация Pages теперь там. Этот сайт потребляет только небольшой
одностороний фид оттуда (`tools/fetch_indology_feed.py`, запускается перед
`generate_renou_layer.py` в `rebuild_and_deploy.yml`) для кросс-сайтового
сравнения Рену; старый путь `/IndologyArchive/` теперь перенаправляет на
Pages нового репозитория.

### Сверка чисел статьи

`article/check_ppv_numbers.py` сверяет все числа в
`article/ppv_submission_article.md` с пересобранной `conferences.db` и
`analytics_output/expanded_classification_deepseek.csv` (для G-шкалы).
Используются phrase-based регулярные выражения по каждой метрике —
агрегаты, серия-уровень, цензурированный блок «Зографские чтения по 2025 г.»,
предварительная программа Зографских чтений 2026 г. и G1/G2/G3 — и
ненулевой код возврата при любом расхождении; pre-submission gate блокируется
до устранения расхождения. Снимок текущих чисел пишется в
`article/hypothesis_output/ppv_numbers_snapshot.{md,json}`.

`article/check_anonymity.py` проверяет double-blind версию
`article/ppv_submission_article_anonymous.md`: в ней не должно быть имени
автора, e-mail, ORCID, почтового адреса или чернового блока перед УДК. Оба
скрипта запускаются в validation и rebuild/deploy workflow перед публикацией.

## Генеалогический трек

Слой «руководитель/ученик» (issue #9) — курируемый, не выводимый из данных.
Схема в `curation/teacher_student_schema.md` задаёт CSV из двенадцати колонок
и правило «не выдумывать»: `status=verified` требует непустого `evidence_url`,
обосновывающего конкретную связь. `pipeline/genealogy.py` — загрузчик с
построчной валидацией (обязательные поля, словари `relationship_type` и
`status`, запрет self-loop); возвращает dataclasses `Relationship` и индексы
`by_advisor` / `by_student`.

`article/work_lineage_candidates.py` производит эвристические подсказки в
`analytics_output/lineage_candidates.csv` по со-авторству (≥ 2 совместных
докладов) и возрастному разрыву (≥ 15 лет). Это отправные точки для ручной
проверки, не утверждения как факты. Загрузчик пока не подключён к
`site_data.json` и страницам профилей — это отдельный шаг, специально
оставленный вне стандартной последовательности сборки.

## Интернационализация и контроль авторитетов

Внешние идентификаторы хранятся в `authority_ids.json` (валидируется по
`authority_ids.schema.json`): на человека — `openalex` / `orcid` / `wikidata`
с полем `confidence`, на организацию — `wikidata`. Q-ID городов и тем — в
`assets/data/geography.json`. Граф знаний в Turtle
`indology_knowledge_graph.ttl` перегенерируется через `generate_lod.py`.

Пайплайн авторитетов никогда не утверждает совпадение без ручной сверки:

1. `scratch/openalex_author_candidates.py` (или `scratch/resume_openalex.py`
   для продолжения прерванного прогона) опрашивает OpenAlex Authors API по
   кириллическому ФИО и латинской транслитерации, скорит кандидатов
   (RU-аффилиация, совпадение фамилии, число работ) и пишет
   `analytics_output/openalex_author_candidates.csv` со `manual_status=todo`.
2. Человек помечает строки `confirmed`. `tools/inject_openalex_matches.py`
   переносит высокоуверенные (≥0.8) совпадения в `authority_ids.json` с
   `confidence='candidate'` (никогда `confirmed` автоматически), доставая
   ORCID/Wikidata из ответа OpenAlex.
3. `tools/generate_wikidata_batch.py` генерит QuickStatements v2-батч
   (`analytics_output/wikidata_batch.txt`) для топ-учёных без Q-ID, с
   ISO-9-транслитерацией и блоком источника. См. `wikidata-guide.md`.
   **Известный дефект:** `Q_INDOLOGIST` и `Q_INDOLOGY` сейчас оба указывают
   на `Q8088479` (это *область*, а не *профессия*); исправить Q-ID для
   `P106` до отправки батча.

`tools/build_interrater_sample.py` и `tools/compute_interrater_agreement.py`
поддерживают расчёт согласованности кодировщиков для тематической разметки.
`tools/freeze_article_data.py` пишет неизменяемый снимок корпуса в
`article/snapshots/<дата>/` под депозицию DOI. Черновик англоязычного data
paper — `article/data_paper_draft.md` (цель: Research Data Journal for the
Humanities and Social Sciences, Brill); `notebooks/example_analysis.py` —
воспроизводимый пример повторного использования.

Подпроект `scratch/` (ростер русскоязычных индологов) собирает русскоязычных
индологов за ~200 лет и кросс-сверяет с участием в Зографских/Рериховских
чтениях (197 индологов, 60 тестов). Самодокументирован в `scratch/roadmap.md`,
`scratch/changelog.md`, `scratch/ai_status.md`. Замечание о достижимости: с
хоста автоматизации надёжно доступен только `en.wikipedia.org`; `ru.wikipedia`
(РКН) и REST/SPARQL Wikidata — нет, поэтому `enwiki_bridge.py` — основной путь,
а ru-/Wikidata-зависимые шаги запускаются с хоста, где есть доступ.

## Технические документы

| Документ | Назначение |
| --- | --- |
| [../data_dictionary.md](https://github.com/gasyoun/IndologyScholars/blob/main/data_dictionary.md) | Схема публичных данных и происхождение полей. |
| [classification-audit.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/classification-audit.md) | Аудит разметки масштаба аргументации. |
| [rinc-review.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/rinc-review.md) | Ручная проверка профилей РИНЦ/eLIBRARY. |
| [ux-ui-audit.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/ux-ui-audit.md) | Аудит интерфейса и приоритеты улучшения пользовательского сценария. |
| [visualisations.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/visualisations.md) | Постоянные ID и исследовательские сценарии для интерактивных визуализаций. |
| [sociology-gatekeeping-editorial-decisions-ru.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/sociology-gatekeeping-editorial-decisions-ru.md) | Редакционные решения по доказательствам, именованию людей и силе утверждений для страниц социологии и гейткипинга. |
| [archive/README.md](https://github.com/gasyoun/IndologyScholars/blob/main/archive/README.md) | Указатель исторических планов, снимков и handoff-файлов. |
| [archive/plans/architecture.md](https://github.com/gasyoun/IndologyScholars/blob/main/archive/plans/architecture.md) | Исторический архитектурный план. |
| [archive/plans/architecture_implementation_plan.md](https://github.com/gasyoun/IndologyScholars/blob/main/archive/plans/architecture_implementation_plan.md) | Запись выполненного усиления архитектуры. |
| [../philology-research-agents/README.md](https://github.com/gasyoun/IndologyScholars/blob/main/philology-research-agents/README.md) | Портативный модуль из шести агентов-промптов для филологии, языкознания и востоковедения, с журнальными профилями редакторов (ППВ, IIJ, ВДИ, ВЯ, JAOS, OLZ) и Haiku-промптом для парсинга Перечня ВАК. Спроектирован для выноса в отдельный репозиторий. |
| [wikidata-guide.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/wikidata-guide.md) | Пошаговое руководство по привязке учёных к Wikidata Q-ID через пайплайн OpenAlex → Wikidata и QuickStatements. |
| [persons-data-policy-ru.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/persons-data-policy-ru.md) | Какие персональные данные публикует архив, исследовательское основание и порядок исправления/возражения для живущих учёных (английская версия: [persons-data-policy.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/persons-data-policy.md)). |
| [../article/data_paper_draft.md](https://github.com/gasyoun/IndologyScholars/blob/main/article/data_paper_draft.md) | Англоязычный data paper: построение корпуса, модель данных, повторное использование (цель: Research Data Journal for the Humanities and Social Sciences). |
| [roster-merge-design.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/roster-merge-design.md) | Дизайн слияния `scratch/`-ростера русскоязычных индологов в корпус (участники обогащаются, неучастники — отдельным реестром). |
| [ru-enrichment-runbook.md](https://github.com/gasyoun/IndologyScholars/blob/main/docs/ru-enrichment-runbook.md) | Пошаговая инструкция Phase-5 обогащения, которое запускается внутри РФ (годы жизни из Wikidata, ru-инфобоксы, скраперы институтов). |

`CHANGELOG.md` и материалы `article/` служат журналом или исследовательскими
снимками; содержащиеся в них числа нужно читать в контексте указанной даты.
Снятые с текущего контура рабочие документы помещаются в `archive/`.

_Dr. Mārcis Gasūns_
