#!/usr/bin/env node
import { runEntry } from '../src/index.mjs';
process.exitCode = runEntry(process.argv.slice(2));
