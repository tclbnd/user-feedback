import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditBundle, cleanCatalogue } from '../castshield.mjs';

test('keeps an ordinary audio link and drops a plain http cover', () => {
  const value = {
    shows: [{
      id: 'morning-read',
      network: 'north',
      audioUrl: 'https://audio.example.com/morning/0001.mp3',
      coverUrl: 'http://art.example.com/covers/morning.jpg',
      notesHtml: '<p>早班车</p>',
    }],
  };
  const result = cleanCatalogue(value);
  assert.equal(result.config.shows[0].audioUrl, value.shows[0].audioUrl);
  assert.equal(Object.hasOwn(result.config.shows[0], 'coverUrl'), false);
  assert.deepEqual(result.dropped, { urls: 1, keys: 0, headers: 0 });
});

test('reports nothing for the published example bundle', () => {
  const folder = fileURLToPath(new URL('../examples/site/', import.meta.url));
  assert.deepEqual(auditBundle(folder), {
    ok: true, unlisted_files: [], unreached_bundles: [], path_issues: [],
    missing_deps: [], sri_issues: [], dep_cycles: [], leak_sites: [],
  });
});
