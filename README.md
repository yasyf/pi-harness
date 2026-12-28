# pi-harness

Profiles, an eval runner, and small harness pieces for the pi coding agent.

## Eval runner (`eval`)

Runs paired coding tasks across two or more arms under per-trial and suite budgets, grades each checkout with the task's `check` command, and reports `pass^1`, `pass^k`, `killed`, `not_run`, flip rate vs. rerun flip rate, median latency, token counts, spend, and package LOC.

The baseline is the first `--arm`. Every other arm's `flip` column is computed against that first arm.

### Task file format

A JSON array of `{id, repo, ref, prompt, check}` objects, stored in the caller's config outside this repository:

- `ref` must be a pinned commit SHA checked out detached into an isolated temporary clone.
- `check` is a shell command whose exit code grades the checkout. Each trial keeps arm `stderr`, `check_rc`, `check_timed_out`, and `check_output`.

### Arms

An arm is a shell command template that runs one task in `{cwd}` and prints one JSON result line with `{ok, seconds, input_tokens, output_tokens, cache_read_tokens, dollars, model}`. Placeholders `{id}`, `{repo}`, `{ref}`, `{prompt}`, `{cwd}`, `{max_dollars}`, and `{max_seconds}` are shell-quoted; other `{...}` text is passed through verbatim.

Built-in arms (`python3 -m eval.arms pi|claude`):

- Both require an explicit `--model` (or `EVAL_MODEL`) so compared arms pin the same model and record it per trial.
- `pi` runs in a fresh `--agent-dir` with only `settings.json` (from `--profile`, or `{}`) and `auth.json`.
- `claude` runs in a fresh `CLAUDE_CONFIG_DIR` with `--setting-sources project` and the trial workspace marked trusted in `.claude.json`, dropping user config (`~/.claude`, user hooks, user plugins, user MCPs) while applying repo `.claude/settings.json`, `CLAUDE.md`, and `AGENTS.md`.

### Budgets and reporting

Set `--run-dollars` to about 5x the median trial cost (for example `5`) so cap kills stay rare:

- A trial stopped by `--run-dollars` or `--run-seconds` is reported under `killed`, never as a failure, and records the spend measured up to the kill (if a wall-killed `claude` trial emits no final `result` event, spend uses the built-in rate table: estimated, wall-killed trials only).
- A trial that would start with less than `--run-dollars` left in `--suite-dollars` or less than `--run-seconds` left in `--suite-seconds` does not run and is reported under `not_run`.

```sh
python3 -m eval \
  --tasks tasks.json \
  --arm "pi-default=python3 -m eval.arms pi --model claude-opus-5-6" \
  --arm "claude=python3 -m eval.arms claude --model claude-opus-5-6" \
  -k 2 \
  --run-dollars 5 \
  --run-seconds 1200 \
  --suite-dollars 40 \
  --suite-seconds 14400 \
  --loc-path eval \
  --out report.json
```
