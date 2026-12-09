import test from 'node:test';
import assert from 'node:assert/strict';
import { cleanJudgeConfig, auditJudgeUi } from '../judgeguard.mjs';

test('cleanJudgeConfig checks callbacks, runtimes, and statement html', () => {
  const res = cleanJudgeConfig({
    problems: [
      {
        problemId: 'p-1',
        contest: 'icpc-2026',
        slug: 'two-sum',
        verdictCallbackUrl: 'https://judge.example.com/verdict',
        editorialUrl: '/editorials/two-sum',
        sampleArchiveUrl: 'http://127.0.0.1/samples.zip',
        verdictSigAlg: 'HMAC-SHA256',
        allowedRuntimes: [' cpp20 ', 'PYTHON3', 'CPP20', 'BASH'],
        statementHtml: '<p>Compute sum</p><script>x()</script>',
        problemCss: 'color: #111111; behavior: url(x.htc)',
      },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.removed.addresses, 1);
  assert.equal(res.removed.runtimes, 1);
  assert.equal(res.config.problems[0].verdictSigAlg, 'hmac-sha256');
  assert.deepEqual(res.config.problems[0].allowedRuntimes, ['CPP20', 'PYTHON3']);
  assert.equal(res.config.problems[0].statementHtml, '<p>Compute sum</p>');
  assert.equal(res.config.problems[0].problemCss, 'color: #111111');
});

test('auditJudgeUi passes on example judge dist', () => {
  const res = auditJudgeUi(new URL('../examples/judge-dist', import.meta.url).pathname);
  assert.equal(res.ok, true);
  assert.deepEqual(res.broken_refs, []);
  assert.deepEqual(res.sri_issues, []);
});
