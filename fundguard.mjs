import { readFileSync } from 'node:fs';

const [mode, path] = process.argv.slice(2);
const result = { ready: true };
if (mode === 'clean') result.housingConfig = JSON.parse(readFileSync(path));
console.log(JSON.stringify(result));
