"""Offline smoke test for the published search page's exact inline script."""

from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class SearchUnicodeTest(unittest.TestCase):
    def test_generated_search_contains_canonical_template(self):
        body = (ROOT / "templates/search_body.html").read_text(encoding="utf-8").strip()
        page = (ROOT / "search.html").read_text(encoding="utf-8")
        self.assertEqual(page.count(body), 1)

    @unittest.skipUnless(NODE, "Node is required to execute the search page's JavaScript")
    def test_search_handles_canonically_equivalent_iast(self):
        result = subprocess.run(
            [NODE, "-e", HARNESS, str(ROOT / "search.html")],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const page = fs.readFileSync(process.argv[1], 'utf8');
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match => match[1])
    .find(source => source.includes("fetch('search-index.json')"));
assert.ok(script, 'Expected the shipped search script');

async function search(title, query) {
    const elements = {};
    const calls = [];
    vm.runInNewContext(script, {
        URLSearchParams,
        location: {search: '?q=' + encodeURIComponent(query)},
        document: {getElementById: id => elements[id] ??= {addEventListener() {}}},
        fetch: async url => {
            calls.push(url);
            return {json: async () => [
                {title, text: '2026', type: 'Presentation', url: '/talk'},
                {title: 'Catalogue', text: '2026 research', type: 'Topic', url: '/catalogue'},
                {title: 'Research notes', text: '2027', type: 'Topic', url: '/notes'},
            ]};
        },
    });
    await new Promise(setImmediate);
    assert.deepEqual(calls, ['search-index.json']);
    return [...elements.results.innerHTML.matchAll(/href="([^"]+)"/g)]
        .map(match => match[1]);
}

(async () => {
    const nfc = 'Rāmāyaṇa';
    const nfd = nfc.normalize('NFD');
    assert.notEqual(nfc, nfd);
    assert.deepEqual(await search(nfd, nfc), ['/talk'], 'NFC query / NFD title');
    assert.deepEqual(await search(nfc, nfd), ['/talk'], 'NFD query / NFC title');
    assert.deepEqual(await search(nfc, 'Ramayana'), [], 'no accent folding');
    assert.deepEqual(await search(nfc, 'fixtureabsenttoken'), []);
    assert.deepEqual((await search(nfc, '2026')).sort(), ['/catalogue', '/talk']);
    assert.ok((await search(nfc, 'research 2026'))[0] === '/catalogue',
        'a two-token match must rank ahead of one-token matches');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
