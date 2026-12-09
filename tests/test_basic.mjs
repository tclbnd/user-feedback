import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { auditBundle, cleanCourseware } from '../courseguard.mjs';

test('clean removes plain http launchUrl while keeping in-site path', () => {
  const input = {
    units: [{
      id: 'u1', course: 'algo', launchUrl: '/lti/u1',
      mediaUrl: 'http://media.example.com/v.mp4', lessonHtml: '<b>导学</b>',
    }],
  };
  const expect = {
    units: [{ id: 'u1', course: 'algo', launchUrl: '/lti/u1', lessonHtml: '<b>导学</b>' }],
  };
  assert.deepEqual(cleanCourseware(input), {
    ok: true, config: expect, removed: { addresses: 1, headers: 0, keys: 0, policies: 0 },
    duplicate_codes: [], prereq_cycles: [],
  });
});

test('audit passes on clean sample course bundle', () => {
  const dir = fileURLToPath(new URL('../examples/bundle/', import.meta.url));
  assert.deepEqual(auditBundle(dir), {
    ok: true, orphan_assets: [], broken_refs: [], sri_issues: [], module_cycles: [], credential_locations: [],
  });
});
