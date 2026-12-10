#!/usr/bin/env node
// 命令行入口：analyze 分析指定工程的多入口裁剪结果，bench 跑标准规模合成图。

import { analyze, analyzeDirectory } from '../src/index.mjs';
import { buildProject } from '../src/bench.mjs';

function parseAnalyzeArgs(args) {
  let root = null;
  let rawEntries = null;
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === '--entries') {
      rawEntries = args[index + 1] ?? null;
      index += 1;
    } else if (arg.startsWith('--entries=')) {
      rawEntries = arg.slice('--entries='.length);
    } else if (!arg.startsWith('--') && root === null) {
      root = arg;
    }
  }
  const entries = rawEntries
    ? rawEntries.split(',').map((item) => item.trim()).filter(Boolean)
    : [];
  return { root, entries };
}

function main(argv) {
  const [command, ...rest] = argv;
  if (command === 'analyze') {
    const { root, entries } = parseAnalyzeArgs(rest);
    if (!root || entries.length === 0) {
      process.stderr.write('usage: eshake analyze <project_dir> --entries e1,e2\n');
      return 2;
    }
    process.stdout.write(`${JSON.stringify(analyzeDirectory(root, entries))}\n`);
    return 0;
  }
  if (command === 'bench') {
    const project = buildProject();
    const started = process.hrtime.bigint();
    const report = analyze(project);
    const seconds = Number(process.hrtime.bigint() - started) / 1e9;
    process.stdout.write(`${JSON.stringify({
      ok: report.ok,
      modules: report.module_count,
      entries: report.entries.length,
      retained_count: report.retained_count,
      eliminated_count: report.eliminated_count,
      conflicts: report.conflicts.length,
      chunks: report.chunks.length,
      shake_ratio: report.shake_ratio,
      digest: report.digest,
      seconds: Math.round(seconds * 1e6) / 1e6,
    })}\n`);
    return 0;
  }
  process.stderr.write('usage: eshake <analyze|bench> ...\n');
  return 2;
}

process.exitCode = main(process.argv.slice(2));
