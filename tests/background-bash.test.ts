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

interface SentMessage {
  message: { customType: string; content: string; display: boolean; details?: unknown };
  options?: { deliverAs?: string; triggerTurn?: boolean };
}

type Handler = (event: unknown, ctx: ExtensionContext) => unknown;

interface SessionOpts {
  sessionId: string;
  mode?: ExtensionContext["mode"];
  env?: NodeJS.ProcessEnv;
}

const CLEAN_ENV: NodeJS.ProcessEnv = { PATH: process.env.PATH };

function makeSession(cwd: string, tasksTempDir: string, opts: SessionOpts) {
  const tools = new Map<string, ToolDefinition<any, any>>();
  const handlers = new Map<string, Handler[]>();
  const sent: SentMessage[] = [];
  const pi = {
    on(event: string, fn: Handler) {
      const list = handlers.get(event) ?? [];
      list.push(fn);
      handlers.set(event, list);
      return () => {};
    },
    registerTool(tool: ToolDefinition<any, any>) {
      tools.set(tool.name, tool);
    },
    sendMessage(message: SentMessage["message"], options?: SentMessage["options"]) {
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

  createBackgroundBashExtension({
    tasksTempDir,
    monitorBatchMs: 10,
    env: opts.env ?? CLEAN_ENV,
  })(pi as unknown as ExtensionAPI);

  const emit = (event: string) => {
    for (const fn of handlers.get(event) ?? []) fn({}, ctx);
  };
  const call = (name: string, params: Record<string, unknown>) => {
    const tool = tools.get(name);
    assert.ok(tool, `tool ${name} not registered`);
    return tool.execute(`tc-${name}`, params, undefined, undefined, ctx as never);
  };
  return { tools, sent, emit, call };
}

function isProcessAlive(pid: number): boolean {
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
  const ccuTui = makeSession(dir, logs, {
    sessionId: "s-ccu",
    mode: "tui",
    env: { ...CLEAN_ENV, CCU_RUN: "run-1" },
  });
  const human = makeSession(dir, logs, { sessionId: "s-human", mode: "tui" });

  try {
    rpc.emit("session_start");
    ccuTui.emit("session_start");
    human.emit("session_start");

    assert.equal(rpc.tools.size, 0);
    assert.equal(ccuTui.tools.size, 0);
    assert.equal(human.tools.has("bash"), false);
    const names = [...human.tools.keys()].sort();
    assert.deepEqual(names, ["BashBackground", "Monitor", "TaskOutput", "TaskStop"]);

    const launched = await human.call("BashBackground", {
      command: `"${process.execPath}" -e "setTimeout(() => console.log('bg-wake-ok'), 60)"`,
      description: "short background job",
    });
    const { taskId, outputFile, status } = launched.details as {
      taskId: string;
      outputFile: string;
      status: string;
    };
    assert.equal(status, "running");
    assert.equal(human.sent.length, 0);

    const out = await human.call("TaskOutput", { task_id: taskId, block: true, timeout: 5000 });
    assert.equal((out.details as { status: string }).status, "completed");
    assert.equal((out.details as { exitCode: number }).exitCode, 0);
    assert.match((out.content[0] as { text: string }).text, /bg-wake-ok/);

    await waitFor(() => human.sent.some((m) => m.message.customType === "task-notification"));
    const wake = human.sent.find((m) => m.message.customType === "task-notification")!;
    assert.deepEqual(wake.options, { deliverAs: "followUp", triggerTurn: true });
    assert.match(wake.message.content, new RegExp(`<task-id>${taskId}</task-id>`));
    assert.match(wake.message.content, /<status>completed<\/status>/);
    assert.match(wake.message.content, /bg-wake-ok/);
    await waitFor(() => {
      return existsSync(outputFile) && readFileSync(outputFile, "utf8").includes("bg-wake-ok");
    });
  } finally {
    human.emit("session_shutdown");
    rmSync(dir, { recursive: true, force: true });
  }
});

test("TaskStop stops only owned process and leaves other sessions running", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-bg-stop-"));
  const logs = join(dir, "logs");
  const sessionA = makeSession(dir, logs, { sessionId: "sess-a" });
  const sessionB = makeSession(dir, logs, { sessionId: "sess-b" });
  let pidB: number | undefined;

  try {
    sessionA.emit("session_start");
    sessionB.emit("session_start");

    const cmd = `"${process.execPath}" -e "setTimeout(() => {}, 30000)"`;
    const runA = await sessionA.call("BashBackground", { command: cmd, description: "job A" });
    const runB = await sessionB.call("BashBackground", { command: cmd, description: "job B" });
    const { taskId: taskIdA, pid: pidA } = runA.details as { taskId: string; pid: number };
    const { taskId: taskIdB, pid: spawnedPidB } = runB.details as { taskId: string; pid: number };
    pidB = spawnedPidB;

    assert.equal(isProcessAlive(pidA), true);
    assert.equal(isProcessAlive(pidB), true);

    const stopForeignId = await sessionA.call("TaskStop", { task_id: taskIdB });
    assert.equal(stopForeignId.isError, true);
    assert.equal(isProcessAlive(pidB), true);

    const stopForeignPid = await sessionA.call("TaskStop", { task_id: String(pidB) });
    assert.equal(stopForeignPid.isError, true);
    assert.equal(isProcessAlive(pidB), true);

    const stopOwn = await sessionA.call("TaskStop", { task_id: taskIdA });
    assert.equal(stopOwn.isError, undefined);
    assert.equal((stopOwn.details as { status: string }).status, "stopped");

    await waitFor(() => !isProcessAlive(pidA));
    assert.equal(isProcessAlive(pidB), true);
    assert.equal(sessionA.sent.length, 0);
  } finally {
    sessionA.emit("session_shutdown");
    sessionB.emit("session_shutdown");
    const b = pidB;
    if (b !== undefined) await waitFor(() => !isProcessAlive(b));
    rmSync(dir, { recursive: true, force: true });
  }
});
