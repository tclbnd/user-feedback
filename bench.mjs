import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

export function replay(clean, audit) {
  const root = mkdtempSync(join(tmpdir(), 'storageshield-'));
  try {
    const dist = join(root, 'dist');
    mkdirSync(dist);
    const modules = Object.create(null);
    const expectedLeaks = 48, policies = 1200;
    for (let i = 0; i < expectedLeaks; i++) {
      const entry = `entry-${i}.mjs`, worker = `worker-${i}.mjs`, chunk = `chunk-${i}.mjs`;
      const files = {
        [entry]: `export const UPLOAD_ACCESS_KEY="fixture_key_${i}";\n//# sourceMappingURL=${entry}.map?v=3\n`,
        [worker]: 'export const worker = true;\n',
        [chunk]: `export const shard = ${i};\n` + '// inventory padding\n'.repeat(260),
      };
      const integrity = Object.create(null);
      for (const [name, content] of Object.entries(files)) {
        writeFileSync(join(dist, name), content);
        integrity[name] = 'sha384-' + createHash('sha384').update(content).digest('base64');
      }
      writeFileSync(join(dist, entry + '.map'), JSON.stringify({
        version: 3, sourceRoot: 'src', sources: [`shard-${i}.ts`], names: [], mappings: 'AAAA;AACA',
      }));
      modules[i] = { entry, worker, chunks: [{ file: chunk, critical: true }], imports: i ? [String(i - 1)] : [], integrity };
    }
    writeFileSync(join(root, 'release.json'), JSON.stringify({ modules }));
    const input = { policies: Array.from({ length: policies }, (_, i) => ({
      id: String(i), uploadUrl: i % 3 ? 'https://upload.example.test/receipt' : 'http://upload.example.test/receipt',
      callbackUrl: 'https://receipts.example.test/relay', maxBytes: 1048576, expiresSeconds: 300,
      mime: ['image/png', 'application/pdf'], extensions: ['.png', '.pdf'],
      publicBucket: false, cors: ['https://inbox.example.test'],
      filenameNote: '<p><strong>Attachment</strong><!-- draft --!></p>',
      description: '<p title="Receipt" style="color:blue">Signed copy</p>',
    })) };
    const decisions = clean(input), report = audit(root);
    const accepted = decisions.filter(item => item.accepted).length;
    const located = report.credentials.filter(hit => hit.original?.source.startsWith('src/')).length;
    const ok = accepted === 800 && located === expectedLeaks && !report.issues.length && !report.cycles.length;
    return { ok, policies, accepted, assets: expectedLeaks * 3, located };
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}
