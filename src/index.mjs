import fs from 'node:fs';
import { parseScenarioText, InvalidInput } from './protocol.mjs';
import { runScenario, runBench } from './runtime.mjs';

const INVALID_PAYLOAD = '{"ok":false,"error":"INVALID"}';

function emitInvalid() {
  process.stdout.write(`${INVALID_PAYLOAD}\n`);
  return 1;
}

function emitJson(value) {
  process.stdout.write(`${JSON.stringify(value)}\n`);
}

async function runSimulateCommand(filePath) {
  let text;
  try {
    text = fs.readFileSync(filePath, 'utf8');
  } catch {
    return emitInvalid();
  }
  let cfg;
  try {
    cfg = parseScenarioText(text);
  } catch (err) {
    if (err instanceof InvalidInput || err instanceof SyntaxError) return emitInvalid();
    return emitInvalid();
  }
  try {
    const { result } = await runScenario(cfg);
    emitJson(result);
    return 0;
  } catch (err) {
    // Defensive: never leak a non-contract payload for a runnable scenario.
    if (process.env.TRAFFICMESH_DEBUG) console.error('[simulate]', err);
    return emitInvalid();
  }
}

async function runBenchCommand() {
  try {
    const result = await runBench();
    emitJson(result);
    return 0;
  } catch (err) {
    if (process.env.TRAFFICMESH_DEBUG) console.error('[bench]', err);
    return emitInvalid();
  }
}

/**
 * CLI contract:
 *   trafficmesh simulate <scenario.json>
 *   trafficmesh bench
 * Anything else (missing/extra args, unknown directive) -> INVALID, exit 1.
 */
export async function runCli(argv) {
  try {
    if (argv.length === 1 && argv[0] === 'bench') {
      return await runBenchCommand();
    }
    if (argv.length === 2 && argv[0] === 'simulate') {
      return await runSimulateCommand(argv[1]);
    }
    return emitInvalid();
  } catch (err) {
    if (process.env.TRAFFICMESH_DEBUG) console.error('[cli]', err);
    return emitInvalid();
  }
}

