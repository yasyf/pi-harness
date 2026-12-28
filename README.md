# pi-harness

Profiles, a non-blocking `ask` extension, and an eval runner for the pi coding agent.

## Install

Install the package with pi:

```sh
pi install git:github.com/yasyf/pi-harness
```

This registers the `ask` extension from `extensions/ask.ts`.

## Profiles

Profiles are plain pi `settings.json` files with no loader code:

- `profiles/remote/settings.json`: headless and remote worker runs. Loads the CLI tool skills (`cc-notes`, `cc-context`, `cc-unichat`, `cc-ui`), `captain-hook` with guard packs and without authoring skills, and `pi-harness` (`ask`). Excludes TUI packages and subagents.
- `profiles/local/settings.json`: interactive local runs. Adds `cc-inbox` (TUI and wake), `cc-present` skills, `cc-slack`'s `slack` skill, and the pinned third-party packages (`pi-web-access`, `@tintinweb/pi-subagents`, `@narumitw/pi-statusline`, `pi-notify`, `@tmustier/pi-usage-extension`).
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
         "extensions": ["+extensions/ask.ts"]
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
