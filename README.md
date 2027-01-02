# pi-harness

Profiles, a non-blocking `ask` extension, and an eval runner for the pi coding agent.

## Install

Install the package with pi:

```sh
pi install git:github.com/yasyf/pi-harness
```

This registers the `ask` extension from `extensions/ask.ts`.

It also registers `extensions/compaction`, which compacts the context the way Iris does. The model decides when: it gets a `<context_window_reminder>` at 25, 50, 75 and 90% of the maximum, and it can call `new_context_window` at a natural break. At the maximum, the same agentic fork runs whether or not the model asked for it. The maximum is the lower of 85% of the model's usable window (`contextWindow - compaction.reserveTokens`) and `PI_COMPACTION_MAX_TOKENS` when that is set.

## Profiles

Profiles are plain pi `settings.json` files with no loader code:

- `profiles/remote/settings.json`: headless and remote worker runs. Loads the CLI tool skills (`cc-notes`, `cc-context`, `cc-unichat`, `cc-ui`), `captain-hook` with guard packs and without authoring skills, and `pi-harness` (`ask`). Excludes TUI packages and subagents.
- `profiles/local/settings.json`: interactive local runs. Adds `cc-inbox`'s pi package, `cc-present` skills, `cc-slack`'s `slack` skill, and the pinned third-party packages (`pi-web-access`, `@tintinweb/pi-subagents`, `@narumitw/pi-statusline`, `pi-notify`, `@tmustier/pi-usage-extension`).
- `profiles/orchestrator/settings.json`: coordinator runs. Starts from `local` and expands only when evals justify additional packages.

### Using a profile locally

`pi --agent-dir <dir>` moves settings, `auth.json`, `models.json`, resources, and the default session store together (see pi's `docs/cli.md`), so do not point `--agent-dir` directly at a profile directory in a git checkout.

For daily interactive use, copy or link the chosen profile to `~/.pi/agent/settings.json`:

```sh
cp profiles/local/settings.json ~/.pi/agent/settings.json
pi update --extensions
```

For an isolated or automated run that shares session storage and uses provider credentials from environment variables, copy the profile's `settings.json` into a fresh agent directory and pass `--session-dir`:

```sh
mkdir -p /path/to/agent-dir
cp profiles/remote/settings.json /path/to/agent-dir/settings.json
pi --agent-dir /path/to/agent-dir --session-dir ~/.pi/agent/sessions
```

On a fresh remote box, copy `profiles/remote/settings.json` into the box's agent directory and provide model credentials through environment variables.

`pi-web-access`'s search-review page listens on loopback by default. To reach it over a tailnet, set `curatorRemote` with `bind` set to the machine's tailnet address in `pi-web-access`'s own `web-search.json` (setting `curatorRemote` to `true` binds every interface). Because the address differs per machine and lives in that package's config, shared profiles do not set it.

## Layering private repository config

Keep public profiles generic. A private repository adds its own packages, filters, and instructions in project-scoped files that pi merges natively:

1. **Project `.pi/settings.json`**: add private packages, adjust `defaultTools` or compaction thresholds, or filter resources from a package already in the user profile using `"autoload": false`. For example, to swap `pi-harness`'s `ask` tool for `cc-present`'s board-backed `ask` extension in one repository:

   ```json
   {
     "packages": [
       {
         "source": "git:github.com/yasyf/pi-harness",
         "autoload": false,
         "extensions": ["-extensions/ask.ts"]
       },
       {
         "source": "git:github.com/yasyf/cc-present",
         "autoload": false,
         "extensions": ["+pi/ask.ts"]
       }
     ]
   }
   ```

2. **Project `AGENTS.md`**: add repository-specific conventions, commands, and workflows. Pi discovers `AGENTS.md` from the agent directory, the working directory, and its ancestors.

## The `ask` tool

`ask` accepts `{ question: string, options?: string[] }`:

- Calls `ctx.ui.select` when `options` is non-empty, or `ctx.ui.input` otherwise, without awaiting the dialog.
- Returns `"asked"` right away so the model can keep working or end its turn without holding the session blocked.
- Does not bind the dialog to the tool's abort signal, so late answers arriving after the tool or turn ends still resolve in both TUI and `--mode rpc`.
- Injects answers with `pi.sendMessage(..., { deliverAs: "followUp", triggerTurn: true })`.
- Aborts pending dialogs and ignores late resolutions on `session_shutdown` (such as `/new`, `/resume`, `/fork`, or `/reload`) so stale extension handles are never called.

## Eval runner (`eval`)

Runs paired coding tasks across two or more arms under per-trial and suite budgets (rotating arm order across tasks and repeats to reduce order drift; per-task drift cancels when `k` is a multiple of the arm count), grades each checkout with the task's `check` command, and reports `pass^1`, `pass^k`, `killed`, `not_run`, flip rate vs. rerun flip rate, median wall and API latency, token counts including cache writes and their dollar share, spend, and package LOC.

The baseline is the first `--arm`. Every other arm's `flip` column is computed against that first arm.

### Task file format

A JSON array of `{id, repo, ref, prompt, check}` objects, stored in the caller's config outside this repository:

- `ref` must be a pinned commit SHA checked out detached into an isolated temporary clone.
- `check` is a shell command whose exit code grades the checkout. Each trial writes its stream JSONL (`stream_path`) and stderr (`stderr_path`) under `--run-dir` (never deleted), and keeps arm `stderr`, `arm_command`, `check_rc`, `check_timed_out`, and `check_output`.

### Arms

An arm is a shell command template that runs one task in `{cwd}` and prints one JSON result line with `{ok, seconds, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cache_write_dollars, dollars, model}`. Placeholders `{id}`, `{repo}`, `{ref}`, `{prompt}`, `{cwd}`, `{max_dollars}`, and `{max_seconds}` are shell-quoted; other `{...}` text is passed through verbatim.

Built-in arms (`python3 -m eval.arms pi|claude`):

- Both require an explicit `--model` (or `EVAL_MODEL`) so compared arms pin the same model and record it per trial, and echo their raw JSONL event stream to stdout before the final result line.
- `pi` runs in a fresh `--agent-dir` with only `settings.json` (from `--profile`, or `{}`) and `auth.json`.
- `claude` runs in a fresh `CLAUDE_CONFIG_DIR` with `--setting-sources project` (configurable via `--setting-sources`) and the trial workspace marked trusted in `.claude.json`, dropping user config (`~/.claude`, user hooks, user plugins, user MCPs) while applying repo `.claude/settings.json`, `CLAUDE.md`, and `AGENTS.md`. Pass `--setting-sources '' --strict-mcp-config` to ignore repo project settings and MCP configs for a harness-only comparison.

### Budgets and reporting

Set `--run-dollars` to about 5x the costliest arm's median (for example `5`) so cap kills stay rare:

- A trial stopped by `--run-dollars` or `--run-seconds` is reported under `killed`, never as a failure, and records the spend measured up to the kill (if a wall-killed `claude` trial emits no final `result` event, spend uses the built-in rate table; `claude` cache-write dollar share also uses that rate table).
- A trial that would start with less than `--run-dollars` left in `--suite-dollars` or less than `--run-seconds` left in `--suite-seconds` does not run and is reported under `not_run`.
- The `--out` report JSON records `run_dir`, `caps` (`run_dollars`, `run_seconds`, `suite_dollars`, `suite_seconds`), arm templates, and each trial's full `arm_command`, `stream_path`, `stderr_path`, and summed `api_seconds` from the stream (`api_seconds` can exceed wall `seconds` when API calls run in parallel; a killed `claude` trial with no `result` event reports `null`).
- Beside the Markdown table on stdout, the runner writes a cc-ui page to `<run-dir>/report.page.json` and ends stdout with `page: <path>`.

```sh
python3 -m eval \
  --tasks tasks.json \
  --arm "pi-default=python3 -m eval.arms pi --model claude-opus-5-6" \
  --arm "claude=python3 -m eval.arms claude --model claude-opus-5-6" \
  --arm "claude-empty=python3 -m eval.arms claude --model claude-opus-5-6 --setting-sources '' --strict-mcp-config" \
  -k 2 \
  --run-dollars 5 \
  --run-seconds 1200 \
  --suite-dollars 40 \
  --suite-seconds 14400 \
  --run-dir run \
  --loc-path eval \
  --out report.json
```

#### Publishing and sharing the report page

- **Outside a `ccu` lane (`local` or `orchestrator`):** publish `<run-dir>/report.page.json` with a fixed page name (never the session's own id; add `--new` only if it refuses), then send the link in a `cc-slack` status DM:

  ```sh
  cc-present show run/report.page.json --session eval-report
  cc-slack dm-status --card '{"status":"done","title":"Eval report","body":"<tailnet-link>"}'
  ```

  Give the `tailnet:` link. Give `url:` only when no `tailnet:` line prints, and say it opens only on this machine.
- **Inside a `ccu` lane:** publish with `ccu page <lane> "$(cat run/report.page.json)"` (refresh in place with `--page <id>`) and send the link with `ccu say`.
- **Refreshing:** rewrite the same file (rerun with the same `--run-dir`) and run the same `cc-present show` command. `update-block` is only for boards whose block ids the agent wrote.
- **Updates and questions:** Every update carries the link; when nothing changed, send none. Questions stay on `cc-present`'s own question cards.
