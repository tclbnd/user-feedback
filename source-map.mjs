import { createHash } from 'node:crypto';

export function credentials(source, file) {
  const pattern = /\b(UPLOAD_ACCESS_KEY|UPLOAD_SECRET_KEY|PREVIEW_SIGNING_TOKEN)\s*[:=]\s*"([a-zA-Z0-9_/-]{12,})"/g;
  const findings = [];
  for (const [line, text] of source.split('\n').entries()) {
    for (const match of text.matchAll(pattern)) {
      const [, key, value] = match;
      const column = match.index + match[0].lastIndexOf(value);
      const fingerprint = createHash('sha256').update(value).digest('hex').slice(0, 12);
      findings.push({ file, key, fingerprint, generated: { line, column }, original: null });
    }
  }
  return findings;
}
