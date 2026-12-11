export function runEntry(argv) {
  if (!argv || argv.length === 0) {
    process.stdout.write('{"ok":false,"error":"INVALID"}\n');
    return 1;
  }
  if (argv[0] === 'evaluate' || argv[0] === 'bench') {
    process.stdout.write('{"ok":false,"error":"NOT_IMPLEMENTED"}\n');
    return 1;
  }
  process.stdout.write('{"ok":false,"error":"INVALID"}\n');
  return 1;
}
