#!/usr/bin/env node
import { runCli } from '../src/index.mjs';

const code = runCli(process.argv.slice(2));
process.exit(code);
