import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "vitest";
import type {
  ExtensionAPI,
  ExtensionContext,
  ToolDefinition,
} from "@earendil-works/pi-coding-agent";
import { createBackgroundBashExtension } from "../extensions/background-bash.ts";

interface Sent {
  message: { customType: string; content: string; display: boolean; details?: unknown };
  options?: { deliverAs?: string; triggerTurn?: boolean };
}

type Handler = (event: unknown, ctx: ExtensionContext) => unknown;

function makeSession(
  cwd: string,
  tasksTempDir: string,
  opts: { sessionId: string; mode?: ExtensionContext["mode"]; env?: NodeJS.ProcessEnv },
) {
  const tools = new Map<string, ToolDefinition<any, any>>();
  const handlers = new Map<string, Handler[]>();
  const sent: Sent[] = [];
  const pi = {
    on(event: string, fn: Handler) {
      handlers.set(event, [...(handlers.get(event) ?? []), fn]);
      return () => {};
    },
    registerTool(tool: ToolDefinition<any, any>) {
      tools.set(tool.name, tool);
    },
    sendMessage(message: Sent["message"], options?: Sent["options"]) {
      sent.push({ message, options });
    },
  };
  const ctx = {
    cwd,
    mode: opts.mode ?? "tui",
    hasUI: (opts.mode ?? "tui") === "tui",
    sessionManager: {
      getSessionId: () => opts.sessionId,
      getSessionFile: () => join(cwd, `${opts.sessionId}.jsonl`),
    },
  } as unknown as ExtensionContext;

  const ext = createBackgroundBashExtension({ tasksTempDir, env: opts.env ?? {} });
  ext(pi as unknown as ExtensionAPI);

  const emit = (event: string) => handlers.get(event)?.forEach((fn) => fn({}, ctx));
  const call = (name: string, params: Record<string, unknown>) => {
    const tool = tools.get(name);
    assert.ok(tool, `tool ${name} not registered`);
    return tool.execute(`tc-${name}`, params, undefined, undefined, ctx as never);
  };
  return { tools, sent, emit, call };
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

test("completion wakes originating human TUI session and gates rpc or ccu sessions", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-bg-wake-"));
  const logs = join(dir, "logs");
  const rpc = makeSession(dir, logs, { sessionId: "s-rpc", mode: "rpc" });
  const ccu = makeSession(dir, logs, { sessionId: "s-ccu", env: { CCU_RUN: "run-1" } });
  const human = makeSession(dir, logs, { sessionId: "s-human" });

  try {
    rpc.emit("session_start");
    ccu.emit("session_start");
    human.emit("session_start");

    assert.equal(rpc.tools.size, 0);
    assert.equal(ccu.tools.size, 0);
    assert.equal(human.tools.has("bash"), false);
    assert.deepEqual([...human.tools.keys()].sort(), ["BashBackground", "Monitor", "TaskStop"]);

    const bg = await human.call("BashBackground", {
      command: `"${process.execPath}" -e "setTimeout(() => console.log('bg-wake-ok'), 60)"`,
      description: "short background job",
    });
    const { taskId, outputFile } = bg.details as { taskId: string; outputFile: string };
    assert.equal(existsSync(outputFile), true);
    assert.equal(human.sent.length, 0);

    await waitFor(() => human.sent.length === 1);
    assert.deepEqual(human.sent[0].options, { deliverAs: "followUp", triggerTurn: true });
    assert.match(human.sent[0].message.content, new RegExp(taskId));
    assert.match(human.sent[0].message.content, /completed \(exit 0\)/);
    assert.match(human.sent[0].message.content, /bg-wake-ok/);
    assert.equal(readFileSync(outputFile, "utf8").includes("bg-wake-ok"), true);

    const mon = await human.call("Monitor", {
      command: `"${process.execPath}" -e "console.log('mon-ok')"`,
      description: "short monitor",
    });
    const monDetails = mon.details as { taskId: string; outputFile: string };
    await waitFor(() => human.sent.length === 2);
    assert.match(human.sent[1].message.content, new RegExp(monDetails.taskId));
    assert.match(human.sent[1].message.content, /mon-ok/);
    assert.equal(readFileSync(monDetails.outputFile, "utf8").includes("mon-ok"), true);
  } finally {
    human.emit("session_shutdown");
    rmSync(dir, { recursive: true, force: true });
  }
});

test("TaskStop stops only owned process and session_shutdown cleans up", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-bg-stop-"));
  const logs = join(dir, "logs");
  const sessionA = makeSession(dir, logs, { sessionId: "sess-a" });
  const sessionB = makeSession(dir, logs, { sessionId: "sess-b" });

  try {
    sessionA.emit("session_start");
    sessionB.emit("session_start");

    const cmd = `"${process.execPath}" -e "console.log(process.pid); setTimeout(() => {}, 30000)"`;
    const runA = await sessionA.call("BashBackground", { command: cmd, description: "job A" });
    const runB = await sessionB.call("BashBackground", { command: cmd, description: "job B" });
    const a = runA.details as { taskId: string; outputFile: string };
    const b = runB.details as { taskId: string; outputFile: string };

    await waitFor(() => /^\d+\s*$/.test(readFileSync(a.outputFile, "utf8")));
    await waitFor(() => /^\d+\s*$/.test(readFileSync(b.outputFile, "utf8")));
    const pidA = Number(readFileSync(a.outputFile, "utf8").trim());
    const pidB = Number(readFileSync(b.outputFile, "utf8").trim());
    assert.equal(isAlive(pidA), true);
    assert.equal(isAlive(pidB), true);

    assert.equal((await sessionA.call("TaskStop", { task_id: b.taskId })).isError, true);
    assert.equal((await sessionA.call("TaskStop", { task_id: String(pidB) })).isError, true);
    assert.equal(isAlive(pidB), true);

    const stopOwn = await sessionA.call("TaskStop", { task_id: a.taskId });
    assert.equal(stopOwn.isError, undefined);
    assert.equal((stopOwn.details as { stopped: boolean }).stopped, true);

    await waitFor(() => !isAlive(pidA));
    assert.equal(isAlive(pidB), true);
    assert.equal(sessionA.sent.length, 0);

    sessionB.emit("session_shutdown");
    await waitFor(() => !isAlive(pidB));
    assert.equal(sessionB.sent.length, 0);
  } finally {
    sessionA.emit("session_shutdown");
    sessionB.emit("session_shutdown");
    rmSync(dir, { recursive: true, force: true });
  }
});
