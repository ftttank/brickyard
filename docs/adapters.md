# Adapters: connecting an agent backend

An **agent backend** is a *Runtime adapter*: a Python class implementing `brickyard.runtime.Runtime`
(start/send/alive/stop/telemetry/...). The daemon only ever calls those methods, so the core names no vendor —
the adapters folder is where a concrete product (a CLI agent, a cloud model worker, ...) is wired in.

Adapters live as drop-in folders under `<repo>/adapters/<vendor>/`. A folder is recognised by an
`adapter.json` manifest. `runtime.load_runtime(spec, options, base_dir=<repo root>)` instantiates
`Class(**options)` from `spec` (`module:Class` or `path/to/file.py:Class`, path relative to the repo root).

## `adapter.json` manifest

One per adapter folder, e.g. `adapters/<vendor>/adapter.json`:

| field         | required | meaning |
|---------------|----------|---------|
| `runtime`     | yes      | `"file.py:Class"` relative to this folder (or an installed `"module:Class"`). Discovery resolves a relative file to `adapters/<vendor>/file.py:Class` — the string `load_runtime` wants. |
| `name`        | no       | display / selector name; defaults to the folder name. |
| `options`     | no       | object of default options passed to `Class(**options)`. Keys starting with `_` are comments and are dropped. |
| `credentials` | no       | what secrets / env vars / files the adapter needs, for the operator (string or list). |
| `install`     | no       | install steps, for the operator (string or list of commands). |
| `description` | no       | one line about the adapter. |
| `models`      | no       | model names the console settings offer in the Model dropdown. |
| `accounts`    | no       | `true`: workers start under the account selected in the console settings (`brickyard/accounts.py`), and the settings show the account picker. |
| `account_help`| no       | one line on how to get a token for another account, shown in that picker. |
| `api_key`     | no       | `{"env": [names], "file": path, "label": text, "url": link}`: where the adapter reads its API key. When the VS Code extension's backend picker finds the key neither in an `env` variable nor in `file`, it asks for it and writes it to `file`. |
| `login`       | no       | `{"check": [args], "command": [args]}`: the agent CLI's own sign-in. `check` exits 0 when signed in; otherwise the VS Code extension's backend picker offers to run `command` in a terminal. Only the Codex manifest has `login`, and the extension runs both commands with the Codex CLI. |

A malformed manifest is **not** skipped silently: `ab adapter list` shows it with a clear error.

The repo's *default* adapter for new policies is still `adapters/default_runtime.json` (`adapter` + `options`);
`init-policy` copies it into a new `policy.json`.

## `ab adapter` CLI

```
ab adapter list                         # discovered adapters; a * marks the one policy.json selects
ab adapter use <name|folder> [--option k=v ...]   # point policy.json runtime at it (keeps every other key)
ab adapter add <folder> [--name N] [--force]       # copy an external adapter folder into adapters/
```

- `use` writes `policy.json` `runtime = {adapter, options}` only, preserving the rest of the file. `--option k=v`
  overrides a manifest default (the value is parsed as JSON when it parses, else kept as a string). Restart the
  daemon to load the new adapter.
- `add` validates an external folder's `adapter.json` and copies it under `adapters/<name>/` so `list`/`use` can
  see it — the "drop a folder in and it connects" path.
- `list` needs no board; `use`/`add` take the family from `--board` (they write
  `families.<family>.runtime` in ~/.config/brickyard/policy.json; there is no per-family policy.json, R4805).

Implementation: `src/brickyard/adapters.py` (`discover`, `find`, `set_runtime`, `cli_adapter`); CLI wiring in
`src/brickyard/cli.py`.
