"""The dashboard talk list and its permalink use the visible catalog filters."""

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const first = source.indexOf('function normalizeSearchText(');
const last = source.indexOf('function toggleViewMode(', first);
assert.ok(first >= 0 && last > first, 'dashboard filter functions not found');

const z = {presentation_id: 'fake-z', title: 'Рамаяна', year: 2025, series: 'Zograf'};
const r = {presentation_id: 'fake-r', title: 'Рамаяна', year: 2024, series: 'Roerich'};
const joint = {presentation_id: 'fake-joint', title: 'Рамаяна', year: 2023, series: 'Zograf'};
const scholar = (name, zograf, roerich, talks) => ({
  name, original_fullname: name, full_name_ru: name, all_affiliations: [],
  zograf_talks: zograf, roerich_talks: roerich, total_talks: talks.length, talks
});
const scholars = [
  scholar('Fixture A', 2, 0, [z, joint]),
  scholar('Fixture B', 1, 1, [joint, r]),
  scholar('Fixture C', 0, 1, [r])
];
const elements = {
  'scholars-search': {value: ''}, 'talks-search': {value: 'рамаяна'},
  'filter-series': {value: 'all'}, 'filter-sort': {value: 'talks-desc'}
};
const location = {href: 'https://example.test/IndologyScholars/?talks=рамаяна'};
const context = {
  state: {currentLang: 'ru'}, CONFERENCE_DATA: {scholars}, URL,
  window: {location},
  history: {replaceState: (_, __, path) => { location.href = new URL(path, location.href).href; }},
  document: {getElementById: id => elements[id] ||= {}},
  TRANSLATIONS: {ru: {queryResultsTitle: '{query}', queryResultsSummary: '{count}',
    queryPermalink: 'Link', zografReadingsLabel: 'Zograf', roerichReadingsLabel: 'Roerich'}},
  renderScholarsTable() {}, escapeHtml: String
};
vm.createContext(context);
vm.runInContext(source.slice(first, last), context);

function choose(series) {
  elements['filter-series'].value = series;
  context.handleFilterChange();
  assert.equal(new URL(elements['talk-query-permalink'].href).searchParams.get('series'),
    series === 'all' ? null : series);
  return elements['talk-query-list'].innerHTML;
}

assert.match(choose('all'), /Zograf/);
const zOnly = choose('zograf');
assert.match(zOnly, /Zograf/);
assert.doesNotMatch(zOnly, /Roerich/);
assert.match(zOnly, /Fixture A; Fixture B/, 'the joint talk must keep both authors');
assert.equal(elements['talk-query-summary'].textContent, '2');

const rOnly = choose('roerich');
assert.match(rOnly, /Roerich/);
assert.doesNotMatch(rOnly, /Zograf/);
assert.equal(elements['talk-query-summary'].textContent, '1');

assert.equal(choose('eastfac-alumni'), '');
assert.equal(elements['talk-query-summary'].textContent, '0');
"""


def test_talk_cards_follow_the_scholar_filter_and_keep_coauthors():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to exercise the browser JavaScript")
    source = (ROOT / "assets/js/main.js").read_text(encoding="utf-8")
    result = subprocess.run(
        [node, "-e", HARNESS], input=source, text=True, encoding="utf-8",
        capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
