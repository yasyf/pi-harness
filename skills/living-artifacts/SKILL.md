---
name: living-artifacts
description: >-
  Use when asked for recurring updates, periodic status checks, or live monitoring. Builds one
  tailnet-reachable interactive page, updates it in place, re-arms a single one-shot wake, and
  pings with the link only when something changed.
---

# Living artifacts

When asked for recurring updates or ongoing status (for example "update me hourly on X"), answer
with one interactive tailnet page that updates in place rather than repeated chat messages.

## 1. Build one tailnet-reachable interactive page

Compose a bare `cc-ui` page document (`{ "title", "glance", "blocks" }`, no `type`) using tables,
charts, diagrams, or status strips so the reader scans state at a glance. Write the JSON to a file
such as `<slug>.page.json` in the session scratch directory or working directory; never inline JSON
in a shell argument or heredoc.

Publish it on the tailnet:

- With `cc-present`: run `cc-present show <file.json> --session <id>` (always pass `--session <id>`
  when `$CC_PRESENT_SESSION_ID` is unset). Share the printed `tailnet:` URL for remote devices and
  use `url:` only when local-only. Never run `tailscale serve` or Funnel.
- Under `ccu` when `cc-present` is unreachable: validate with `ccu check page <doc>` and publish
  with `ccu page <about> <doc>`.

## 2. Update the page in place

Keep the same URL across refreshes so earlier links stay current:

- Standalone page opened with `cc-present show`: rewrite the same `.page.json` file and re-run
  `cc-present show <file.json> --session <id>`. Never pass `--replace`, which closes the open
  artifact and mints a new URL.
- Block on an open `cc-present` board: run `cc-present update-block <file> --session <id>`, or
  replace the full board document with `cc-present push <file> --session <id>` (validate offline
  with `--dry-run`).
- `ccu` page: revise in place with `ccu page --page <id> <about> <doc>`.

## 3. Re-arm one one-shot wake (never cron)

If the data is purely mechanical and the page can fetch it live, arm no wake at all. Otherwise
schedule **one** one-shot wake for the next interval and end your turn. Never hold the session
open, never sleep or poll, and never create a cron job or schedule table:

- Under `ccu`: run `ccu task <ask> "<brief>" --at <eta>` (for example `--at 1h`). `ccu task` is for
  coordinator and owner lanes; a worker lane asks its coordinator with `ccu tell "<text>"`.
- Outside `ccu`: use whatever one-shot wake primitive the host provides; if the host provides none,
  say so instead of looping.

## 4. Ping with the link only when something changed

Send notifications through the host's configured channel (such as `cc-slack dm-status`,
`cc-slack send --channel <id> --text`, `ccu say`, or chat). Never repeat the page body in prose:

- **First turn:** create the page, arm one wake, and send the link with a 1-2 line state summary.
- **Each wake:** compare current state against the last published state. If something meaningful
  changed, update the page in place, send a short delta with the same link, re-arm one wake, and
  end the turn. If nothing changed, skip the ping, re-arm one wake, and end the turn.
- **When done:** stop re-arming once the tracked condition finishes or the user asks to stop, and
  send one final ping with the terminal state and link.
