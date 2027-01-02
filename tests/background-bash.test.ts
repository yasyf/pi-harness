import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "vitest";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import backgroundBashExtension from "../extensions/background-bash.ts";

function makeSession(cwd: string, logs: string, mode: ExtensionContext["mode"] = "tui") {
  const tools = new Map<string, any>();
  const handlers = new Map<string, Array<(e: unknown, c: ExtensionContext) => unknown>>();
  const sent: Array<{ message: { content: string }; options?: unknown }> = [];
  const pi = {
    on(event: string, fn: (e: unknown, c: ExtensionContext) => unknown) {
      handlers.set(event, [...(handlers.get(event) ?? []), fn]);
      return () => {};
    },
    registerTool: (tool: { name: string }) => tools.set(tool.name, tool),
    sendMessage(message: { content: string }, options?: unknown) {
      sent.push({ message, options });
    },
  };
  const ctx = { cwd, mode } as ExtensionContext;
  backgroundBashExtension(pi as unknown as ExtensionAPI, logs);
  return {
    tools,
    sent,
    emit: (event: string) => handlers.get(event)?.forEach((fn) => fn({}, ctx)),
    call: (name: string, params: Record<string, unknown>) =>
      tools.get(name).execute(`tc-${name}`, params, undefined, undefined, ctx),
  };
}

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return (err as NodeJS.ErrnoException).code !== "ESRCH";
  }
}

async function waitFor(predicate: () => boolean, timeoutMs = 5000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  throw new Error(`Timed out after ${timeoutMs}ms`);
}

test("completion wakes tui session once and skips non-tui modes", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-bg-wake-"));
  const logs = join(dir, "logs");
  const rpc = makeSession(dir, logs, "rpc");
  const tui = makeSession(dir, logs);
  try {
    rpc.emit("session_start");
    tui.emit("session_start");
    assert.equal(rpc.tools.size, 0);
    assert.deepEqual([...tui.tools.keys()].sort(), ["BashBackground", "TaskStop"]);

    const cmd = `"${process.execPath}" -e "setTimeout(() => console.log('bg-wake-ok'), 40)"`;
    const { details } = await tui.call("BashBackground", { command: cmd, description: "job" });
    assert.equal(statSync(details.outputFile).mode & 0o777, 0o600);
    assert.equal(tui.sent.length, 0);

    await waitFor(() => tui.sent.length === 1);
    assert.deepEqual(tui.sent[0].options, { deliverAs: "followUp", triggerTurn: true });
    assert.match(tui.sent[0].message.content, new RegExp(details.taskId));
    assert.match(tui.sent[0].message.content, /completed \(exit 0\)/);
    assert.match(tui.sent[0].message.content, /bg-wake-ok/);
    assert.equal(readFileSync(details.outputFile, "utf8").includes("bg-wake-ok"), true);
    await new Promise((resolve) => setTimeout(resolve, 60));
    assert.equal(tui.sent.length, 1);
  } finally {
    tui.emit("session_shutdown");
    rmSync(dir, { recursive: true, force: true });
  }
});

test("TaskStop ends only its own process and session_shutdown cleans up", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-bg-stop-"));
  const logs = join(dir, "logs");
  const a = makeSession(dir, logs);
  const b = makeSession(dir, logs);
  try {
    a.emit("session_start");
    b.emit("session_start");
    const cmd = `"${process.execPath}" -e "console.log(process.pid); setTimeout(() => {}, 30000)"`;
    const runA = (await a.call("BashBackground", { command: cmd })).details;
    const runB = (await b.call("BashBackground", { command: cmd })).details;

    const pidOf = (file: string) => readFileSync(file, "utf8").trim();
    await waitFor(() => /^\d+$/.test(pidOf(runA.outputFile)));
    await waitFor(() => /^\d+$/.test(pidOf(runB.outputFile)));
    const [pidA, pidB] = [Number(pidOf(runA.outputFile)), Number(pidOf(runB.outputFile))];

    assert.equal((await a.call("TaskStop", { task_id: runB.taskId })).isError, true);
    assert.equal((await a.call("TaskStop", { task_id: String(pidB) })).isError, true);
    assert.equal((await a.call("TaskStop", { task_id: runA.taskId })).isError, undefined);
    await waitFor(() => !isAlive(pidA));
    assert.equal(isAlive(pidB), true);
    assert.equal(a.sent.length, 0);

    b.emit("session_shutdown");
    await waitFor(() => !isAlive(pidB));
    assert.equal(b.sent.length, 0);
  } finally {
    a.emit("session_shutdown");
    b.emit("session_shutdown");
    rmSync(dir, { recursive: true, force: true });
  }
});
