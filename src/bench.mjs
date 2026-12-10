// 标准规模合成图：1600 片叶子、100 个中转、96 个汇总桶、200 个星号环模块与 4 个入口。

const LEAVES = 1600;
const MIDS = 100;
const BARRELS = 96;
const RING = 200;
const FAN = 16;

function pad(value, width) {
  return String(value).padStart(width, '0');
}

export function leafPath(index) {
  return `leaf/${pad(Math.floor(index / 50), 2)}/${pad(index, 4)}.mjs`;
}

export function midPath(index) {
  return `mid/${pad(index, 2)}.mjs`;
}

export function barrelPath(index) {
  return `barrel/${pad(index, 2)}.mjs`;
}

export function ringPath(index) {
  return `ring/${pad(index, 3)}.mjs`;
}

export function entryPath(index) {
  return `entry/e${index}.mjs`;
}

function up(from, to) {
  const depth = from.split('/').length - 1;
  return '../'.repeat(depth) + to;
}

export function buildProject() {
  const files = new Map();
  for (let index = 0; index < LEAVES; index += 1) {
    const path = leafPath(index);
    const lines = [];
    for (let slot = 0; slot < 2; slot += 1) {
      lines.push(`export const v${slot}_${index} = ${index * 10 + slot};`);
    }
    lines.push(`export function use_${index}() { return v0_${index} + v1_${index}; }`);
    lines.push(`const hidden_${index} = v1_${index};`);
    lines.push(`export const tail_${index} = hidden_${index};`);
    files.set(path, `${lines.join('\n')}\n`);
  }
  for (let index = 0; index < MIDS; index += 1) {
    const path = midPath(index);
    const lines = [];
    for (let slot = 0; slot < FAN; slot += 1) {
      const leaf = (index * FAN + slot) % LEAVES;
      lines.push(`export { use_${leaf} as p${index}_${slot} } from '${up(path, leafPath(leaf))}';`);
    }
    lines.push(`export const mv${index} = ${index};`);
    if (index === 0 || index === 4) lines.push(`export const clash = ${index};`);
    files.set(path, `${lines.join('\n')}\n`);
  }
  for (let index = 0; index < BARRELS; index += 1) {
    const path = barrelPath(index);
    const lines = [
      `export * from '${up(path, midPath(index))}';`,
      `export * from '${up(path, midPath((index + 4) % MIDS))}';`,
    ];
    files.set(path, `${lines.join('\n')}\n`);
  }
  for (let index = 0; index < RING; index += 1) {
    const path = ringPath(index);
    const lines = [
      `export * from '${up(path, ringPath((index + 1) % RING))}';`,
      `export const rv${index} = ${index};`,
    ];
    files.set(path, `${lines.join('\n')}\n`);
  }
  const entries = [];
  for (let index = 0; index < 4; index += 1) {
    const path = entryPath(index);
    const lines = [];
    const first = index * 24;
    if (index === 0) {
      lines.push(`export * from '${up(path, barrelPath(0))}';`);
    }
    for (let slot = index === 0 ? 1 : 0; slot < 24; slot += 1) {
      const barrel = first + slot;
      lines.push(`import { mv${barrel} } from '${up(path, barrelPath(barrel))}';`);
      lines.push(`export const take${barrel} = mv${barrel};`);
    }
    if (index === 1) {
      lines.push(`import * as ring from '${up(path, ringPath(0))}';`);
      lines.push('export const ringPick = ring.rv0 + ring.rv199;');
    }
    if (index === 3) {
      lines.push(`import * as wide from '${up(path, midPath(7))}';`);
      lines.push('export const wideCount = Object.keys(wide).length;');
    }
    files.set(path, `${lines.join('\n')}\n`);
    entries.push(path);
  }
  return {
    files,
    entries,
    manifest: { name: 'eshake-bench', type: 'module', sideEffects: ['./ring/000.mjs'] },
  };
}
