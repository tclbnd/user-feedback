import { posix } from 'node:path';

export function locate(file, code, read, marker) {
  const match = /^\s*\/\/# sourceMappingURL=([a-z0-9_./-]+\.map)\s*$/m.exec(code);
  if (!match) return [];
  try {
    const source = JSON.parse(read(posix.join(posix.dirname(file), match[1]))?.toString('utf8') ?? 'null');
    if (source?.version !== 3 || source.mappings !== 'AAAA' || source.sourceRoot || typeof source.sources?.[0] !== 'string') return [];
    const first = source.sourcesContent?.[0]?.split('\n')[0] ?? '';
    return [...first.matchAll(marker)].map(result => ({
      generated: { file, line: 1, column: 1 },
      original: { file: source.sources[0], line: 1, column: result.index + 1 },
      kind: result[1].toLowerCase(),
    }));
  } catch {
    return [];
  }
}
