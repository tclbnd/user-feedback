# cmdguard

Zero-dependency Python 3.9 AI agent shell command sandbox lexer, metacharacter injection guard, allowlisted environment expander, workspace/symlink path-escape detector, and tiered approval policy engine.

## Layout

- `cmdguard/__init__.py`, `cmdguard/lexer.py`, `cmdguard/policy.py`: Exports `GuardSchemaError`, `tokenize_command`, `resolve_workspace_path`, `audit_command`, `evaluate_case`.
- `cmdguard_check.py`: CLI entry point; `fixtures/`: JSON cases (`basic_cmdguard.json`, `strict_cmdguard.json`); `tests/test_cmdguard.py`: `unittest` suite.

## CLI & Input JSON

```bash
python3 -B cmdguard_check.py fixtures/basic_cmdguard.json [more_cases.json ...]
```

Prints a JSON array (argument order) to `stdout`; exits `0` if all cases have valid schemas, `1` if any fails, `2` if no arguments are given.

Case object fields:
- `name` (optional `str`, defaults to file stem).
- `operations` (`list[dict]`):
  - `audit`: `{"op": "audit", "policy": Policy, "command": str, "cwd"?: str, "env"?: dict[str, str]}`.
  - `audit_batch`: `{"op": "audit_batch", "policy": Policy, "commands": list[{"id": str, "command": str, "cwd"?: str, "env"?: dict[str, str]}]}`.

`Policy` fields:
- `workspace_root` (required absolute POSIX path `str`, e.g. `"/workspace"`).
- `allowed_env_keys` (optional `list[str]`, default `[]`).
- `symlinks` (optional `dict[str, str]`, default `{}`): virtual symlink map from absolute path inside workspace to target path (absolute or relative to the link's parent directory).
- `commands` (required `dict[str, CommandRule]`): map of allowed bare command names (no `/`) to rule objects:
  - `blocked_flags` (optional `list[str]`, default `[]`): flags that cause immediate `"deny"` (`BLOCKED_FLAG`).
  - `approval_flags` (optional `list[str]`, default `[]`): flags that escalate to `"require_approval"` (`APPROVAL_REQUIRED_FLAG`).
  - `path_arg_start` (optional `int >= 0`, default `0`): 0-based index among positional arguments from which positional args are treated as filesystem paths (`None` disables positional path checking; e.g. for `grep`, `path_arg_start: 1` means positional arg 0 is pattern and positional args 1+ are paths).
  - `path_flags` (optional `list[str]`, default `[]`): flags whose value (`--flag=val` or `--flag val` / `-o val`) is audited as a filesystem path.
  - `max_args` (optional `int >= 0 | null`, default `null`): maximum number of arguments after command name (`TOO_MANY_ARGS`).

Schema violations (non-dict case, non-list `operations`, unknown `op`, missing/non-absolute `workspace_root`, non-dict `commands`, command rule name containing `/`, `bool` or `< 0` ints for `max_args`/`path_arg_start`, non-str `command`, `cwd` not absolute or outside normalized `workspace_root`, non-str `env` keys/values) return `{"name": "...", "valid": false, "error": "<message>", "results": []}` with exit code `1`.

## Security & Sandbox Rules

- **Lexical Tokenization & Injection Blocking**:
  - Whitespace (` `, `\t`) separates tokens; `\n` or `\r` outside single quotes is rejected (`CHAIN_OPERATOR_FORBIDDEN`).
  - Single quotes `'...'`: completely literal (no escapes, no `$` expansion, no operator interpretation).
  - Double quotes `"..."`: supports `\"`, `\\`, `\$`; unescaped `$(` or backtick `` ` `` triggers `COMMAND_SUBSTITUTION`; unescaped `$NAME` or `${NAME}` undergoes env expansion.
  - Unquoted text: `\` escapes the next character; unescaped `$(` or `` ` `` -> `COMMAND_SUBSTITUTION`; unescaped `|`, `||`, `&&`, `;`, `&` -> `CHAIN_OPERATOR_FORBIDDEN`; unescaped `>`, `>>`, `<` -> `REDIRECTION_FORBIDDEN`.
  - Unterminated quotes or dangling trailing `\` -> `UNCLOSED_QUOTE`. Empty token list -> `EMPTY_COMMAND`.
  - Adjacent segments without whitespace merge into one token.
- **Allowlisted Environment Expansion**:
  - For every unquoted or double-quoted `$NAME` / `${NAME}` (valid identifier `[A-Za-z_][A-Za-z0-9_]*`): if `NAME` is not in `policy.allowed_env_keys`, deny with `DISALLOWED_ENV_VAR`. Otherwise expand to `env.get(NAME, "")`.
- **Command & Flag Evaluation**:
  - `argv[0]` must be in `policy.commands` (else `COMMAND_NOT_ALLOWED`).
  - Arguments before `--`: `--foo=bar` splits into flag `--foo` and attached value `bar`; grouped short flags `-abc` (when not starting with `--` and `len > 2`, and not a path flag with attached value) expand into `-a`, `-b`, `-c`. After `--`, all remaining tokens are strictly positional.
  - Check `blocked_flags` (`BLOCKED_FLAG`, `"deny"`) and `approval_flags` (`APPROVAL_REQUIRED_FLAG`, `"require_approval"`).
  - If `max_args` is set and `len(argv) - 1 > max_args`, deny with `TOO_MANY_ARGS`.
- **Workspace Path & Symlink Escape Guard**:
  - Any path argument starting with `~` -> `PATH_ESCAPE`.
  - Join relative paths onto `cwd` (defaults to normalized `workspace_root`), lexically normalize `.` and `..`.
  - Resolve virtual `policy.symlinks` iteratively component-by-component (up to 16 hops; exceeding 16 hops -> `SYMLINK_LOOP`), re-normalizing after each hop.
  - Final resolved path must equal normalized `workspace_root` or start with `normalized_root + "/"` (preventing `/workspace2` prefix bypass); otherwise deny with `PATH_ESCAPE`.
- **Decision Priority**:
  - Any deny-class violation -> `decision: "deny"`.
  - Else any `APPROVAL_REQUIRED_FLAG` -> `decision: "require_approval"`.
  - Else -> `decision: "allow"`.
  - `reasons` lists deduplicated sorted violation codes.

## Output Contract

```json
[{
  "name": "basic_cmdguard",
  "valid": true,
  "error": null,
  "results": [
    {
      "op": "audit",
      "decision": "allow",
      "command": "cat",
      "argv": ["cat", "src/app.py"],
      "resolved_paths": ["/workspace/src/app.py"],
      "reasons": []
    }
  ]
}]
```

Invalid case schema: `{"name": "...", "valid": false, "error": "<message>", "results": []}`.
