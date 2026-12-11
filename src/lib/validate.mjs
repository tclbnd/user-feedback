// Strict structural validation for the bundlegraph input protocol.
// Any violation throws an InvalidSpecError.

export class InvalidSpecError extends Error {
  constructor(message) {
    super(message);
    this.name = 'InvalidSpecError';
  }
}

function fail(message) {
  throw new InvalidSpecError(message);
}

function isPlainObject(v) {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function isNonEmptyString(v) {
  return typeof v === 'string' && v.length > 0;
}

function isBool(v) {
  return v === true || v === false;
}

function isNonNegativeInt(v) {
  return Number.isInteger(v) && v >= 0;
}

function checkLocation(loc, label) {
  if (!isPlainObject(loc)) fail(label + ' must be an object');
  if (!isNonEmptyString(loc.code)) fail(label + '.code must be a non-empty string');
  if (!Number.isInteger(loc.line) || loc.line < 1) fail(label + '.line must be a 1-based positive integer');
  if (!Number.isInteger(loc.col) || loc.col < 0) fail(label + '.col must be a 0-based non-negative integer');
}

function checkImport(imp, label) {
  if (!isPlainObject(imp) || !isNonEmptyString(imp.from) || !isNonEmptyString(imp.imported)) {
    fail(label + ' entries require non-empty from and imported strings');
  }
}

export function validateSpec(spec) {
  if (!isPlainObject(spec)) fail('spec must be a JSON object');

  // entries -----------------------------------------------------------------
  if (!Array.isArray(spec.entries) || spec.entries.length === 0) {
    fail('entries must be a non-empty array');
  }
  const entryNames = new Set();
  for (const e of spec.entries) {
    if (!isPlainObject(e)) fail('each entry must be an object');
    if (!isNonEmptyString(e.name)) fail('entry.name must be a non-empty string');
    if (entryNames.has(e.name)) fail('duplicate entry name: ' + e.name);
    entryNames.add(e.name);
    if (!isNonEmptyString(e.module)) fail('entry.module must be a non-empty string');
    if (!Array.isArray(e.usedExports) || e.usedExports.length === 0) {
      fail('entry.usedExports must be a non-empty string array');
    }
    for (const u of e.usedExports) {
      if (!isNonEmptyString(u)) fail('entry.usedExports entries must be non-empty strings');
    }
  }

  // modules -----------------------------------------------------------------
  if (!isPlainObject(spec.modules) || Object.keys(spec.modules).length === 0) {
    fail('modules must be a non-empty object');
  }
  const modules = spec.modules;
  const moduleNames = new Set(Object.keys(modules));
  for (const path of Object.keys(modules)) {
    const mod = modules[path];
    if (!isPlainObject(mod)) fail('module ' + path + ' must be an object');
    if (mod.sideEffects !== undefined && !isBool(mod.sideEffects)) {
      fail('module ' + path + '.sideEffects must be boolean');
    }
    if (mod.sideEffectCode !== undefined) {
      checkLocation(mod.sideEffectCode, 'module ' + path + '.sideEffectCode');
      if (mod.sideEffectCode.deps !== undefined) {
        if (!Array.isArray(mod.sideEffectCode.deps)) fail('module ' + path + '.sideEffectCode.deps must be an array');
        for (const d of mod.sideEffectCode.deps) {
          if (!isNonEmptyString(d)) fail('module ' + path + '.sideEffectCode.deps entries must be non-empty strings');
        }
      }
      if (mod.sideEffectCode.imports !== undefined) {
        if (!Array.isArray(mod.sideEffectCode.imports)) fail('module ' + path + '.sideEffectCode.imports must be an array');
        for (const imp of mod.sideEffectCode.imports) checkImport(imp, path + '.sideEffectCode.imports');
      }
    }
    if (mod.symbols !== undefined) {
      if (!isPlainObject(mod.symbols)) fail('module ' + path + '.symbols must be an object');
      for (const symName of Object.keys(mod.symbols)) {
        const sym = mod.symbols[symName];
        if (!isPlainObject(sym)) fail('symbol ' + path + '.' + symName + ' must be an object');
        checkLocation(sym, 'symbol ' + path + '.' + symName);
        if (sym.deps !== undefined) {
          if (!Array.isArray(sym.deps)) fail('symbol ' + path + '.' + symName + '.deps must be an array');
          for (const d of sym.deps) {
            if (!isNonEmptyString(d)) fail('symbol ' + path + '.' + symName + '.deps entries must be non-empty strings');
          }
        }
        if (sym.imports !== undefined) {
          if (!Array.isArray(sym.imports)) fail('symbol ' + path + '.' + symName + '.imports must be an array');
          for (const imp of sym.imports) checkImport(imp, path + '.' + symName + '.imports');
        }
      }
    }
    if (mod.exports !== undefined) {
      if (!isPlainObject(mod.exports)) fail('module ' + path + '.exports must be an object');
      for (const exportName of Object.keys(mod.exports)) {
        if (!isNonEmptyString(exportName)) fail('module ' + path + ' has an empty export name');
        const target = mod.exports[exportName];
        if (typeof target !== 'string' && !isPlainObject(target)) {
          fail('module ' + path + '.exports.' + exportName + ' must be a local name string or re-export object');
        }
        if (isPlainObject(target)) {
          if (!isNonEmptyString(target.from) || !isNonEmptyString(target.imported)) {
            fail('module ' + path + '.exports.' + exportName + ' re-export requires non-empty from and imported');
          }
        }
      }
    }
    if (mod.exportAll !== undefined) {
      if (!Array.isArray(mod.exportAll)) fail('module ' + path + '.exportAll must be an array');
      for (const src of mod.exportAll) {
        if (!isNonEmptyString(src)) fail('module ' + path + '.exportAll entries must be non-empty strings');
      }
    }
    if (mod.sideEffectImports !== undefined) {
      if (!Array.isArray(mod.sideEffectImports)) fail('module ' + path + '.sideEffectImports must be an array');
      for (const src of mod.sideEffectImports) {
        if (!isNonEmptyString(src)) fail('module ' + path + '.sideEffectImports entries must be non-empty strings');
      }
    }
    if (mod.dynamicImports !== undefined) {
      if (!Array.isArray(mod.dynamicImports)) fail('module ' + path + '.dynamicImports must be an array');
      const chunkNames = new Set();
      for (const dyn of mod.dynamicImports) {
        if (!isPlainObject(dyn)) fail('module ' + path + '.dynamicImports entries must be objects');
        if (!isNonEmptyString(dyn.chunkName) || !isNonEmptyString(dyn.from) || !isNonEmptyString(dyn.imported)) {
          fail('module ' + path + '.dynamicImports entries require non-empty chunkName/from/imported');
        }
        if (chunkNames.has(dyn.chunkName)) fail('duplicate dynamic chunk name ' + dyn.chunkName + ' in ' + path);
        chunkNames.add(dyn.chunkName);
      }
    }
  }

  // splitConfig -------------------------------------------------------------
  let minChunks = 2;
  let minSize = 100;
  if (spec.splitConfig !== undefined) {
    if (!isPlainObject(spec.splitConfig)) fail('splitConfig must be an object');
    if (spec.splitConfig.minChunks !== undefined) {
      minChunks = spec.splitConfig.minChunks;
      if (!Number.isInteger(minChunks) || minChunks < 2) fail('splitConfig.minChunks must be an integer >= 2');
    }
    if (spec.splitConfig.minSize !== undefined) {
      minSize = spec.splitConfig.minSize;
      if (!isNonNegativeInt(minSize)) fail('splitConfig.minSize must be a non-negative integer');
    }
  }

  // Cross-reference validation ----------------------------------------------
  for (const e of spec.entries) {
    if (!moduleNames.has(e.module)) fail('entry ' + e.name + ' references unknown module: ' + e.module);
  }
  // Dynamic chunk names must not shadow entry chunk names or the reserved
  // "shared" chunk name, otherwise chunk identity would be ambiguous.
  const reservedChunkNames = new Set(entryNames);
  reservedChunkNames.add('shared');
  const dynamicChunkNames = new Set();
  for (const path of Object.keys(modules)) {
    for (const dyn of modules[path].dynamicImports || []) {
      if (reservedChunkNames.has(dyn.chunkName)) {
        fail('dynamic chunk name "' + dyn.chunkName + '" conflicts with an entry or reserved name in ' + path);
      }
      if (dynamicChunkNames.has(dyn.chunkName)) {
        fail('dynamic chunk name "' + dyn.chunkName + '" is declared in more than one module');
      }
      dynamicChunkNames.add(dyn.chunkName);
    }
  }
  for (const path of Object.keys(modules)) {
    const mod = modules[path];
    const symbols = mod.symbols || {};
    const checkImpList = (list, label) => {
      for (const imp of list || []) {
        if (!moduleNames.has(imp.from)) fail(label + ' in ' + path + ' references unknown module: ' + imp.from);
      }
    };
    checkImpList(mod.sideEffectCode && mod.sideEffectCode.imports, path + '.sideEffectCode.imports');
    if (mod.sideEffectCode) {
      for (const d of mod.sideEffectCode.deps || []) {
        if (!Object.prototype.hasOwnProperty.call(symbols, d)) {
          fail('sideEffectCode in ' + path + ' depends on unknown local symbol: ' + d);
        }
      }
    }
    for (const symName of Object.keys(symbols)) {
      const sym = symbols[symName];
      for (const d of sym.deps || []) {
        if (!Object.prototype.hasOwnProperty.call(symbols, d)) {
          fail('symbol ' + path + '.' + symName + ' depends on unknown local symbol: ' + d);
        }
      }
      checkImpList(sym.imports, path + '.' + symName + '.imports');
    }
    for (const exportName of Object.keys(mod.exports || {})) {
      const target = mod.exports[exportName];
      if (typeof target === 'string') {
        if (!Object.prototype.hasOwnProperty.call(symbols, target)) {
          fail('export ' + path + '.' + exportName + ' maps to unknown local symbol: ' + target);
        }
      } else if (!moduleNames.has(target.from)) {
        fail('re-export ' + path + '.' + exportName + ' references unknown module: ' + target.from);
      }
    }
    for (const src of mod.exportAll || []) {
      if (!moduleNames.has(src)) fail('exportAll in ' + path + ' references unknown module: ' + src);
    }
    for (const src of mod.sideEffectImports || []) {
      if (!moduleNames.has(src)) fail('sideEffectImport in ' + path + ' references unknown module: ' + src);
    }
    for (const dyn of mod.dynamicImports || []) {
      if (!moduleNames.has(dyn.from)) fail('dynamicImport in ' + path + ' references unknown module: ' + dyn.from);
    }
  }

  return { minChunks, minSize };
}
