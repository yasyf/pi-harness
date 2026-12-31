import { spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createWriteStream, existsSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const MAX_TAIL_CHARS = 32_768;
const DEFAULT_MONITOR_TIMEOUT_MS = 300_000;
const DEFAULT_MONITOR_BATCH_MS = 50;
const DEFAULT_TASK_OUTPUT_TIMEOUT_MS = 30_000;
const SIGKILL_GRACE_MS = 2000;
const MAX_TIMEOUT_MS = 2_147_483_647;
const CCU_ENV_VARS = ["CCU_RUN", "CCU_RUN_FILE", "HOOKS_CCU_RUN", "HOOKS_CCU"] as const;

type TaskStatus = "running" | "completed" | "failed" | "stopped" | "timed_out";

interface ManagedTask {
  id: string;
  sessionId: string;
  type: "shell" | "monitor";
  description: string;
  outputFile: string;
  child: ChildProcess;
  status: TaskStatus;
  exitCode: number | null;
  signal: NodeJS.Signals | null;
  outputTail: string;
  timeoutHandle: ReturnType<typeof setTimeout> | null;
  monitorFlushHandle: ReturnType<typeof setTimeout> | null;
  monitorLineBuffer: string;
  monitorPendingLines: string[];
  suppressNotification: boolean;
  done: Promise<void>;
  resolveDone: () => void;
}

interface TaskDetails {
  taskId: string;
  found?: boolean;
  status?: TaskStatus;
  exitCode?: number | null;
  outputFile?: string;
  pid?: number;
}

export interface BackgroundBashOptions {
  monitorBatchMs?: number;
  tasksTempDir?: string;
  env?: NodeJS.ProcessEnv;
}

export function isHumanTuiSession(
  mode: ExtensionContext["mode"],
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  return mode === "tui" && CCU_ENV_VARS.every((key) => !env[key]?.trim());
}

function isValidTimeout(value: number | undefined, allowZero = false): value is number {
  return (
    typeof value === "number" && Number.isFinite(value) && (allowZero ? value >= 0 : value > 0)
  );
}

function toolReply(text: string, details: TaskDetails, isError?: true) {
  return { content: [{ type: "text" as const, text }], details, ...(isError ? { isError } : {}) };
}

function resolveShell(): { shell: string; args: string[] } {
  if (process.platform === "win32") {
    return { shell: process.env.ComSpec || "cmd.exe", args: ["/d", "/s", "/c"] };
  }
  return { shell: existsSync("/bin/bash") ? "/bin/bash" : "/bin/sh", args: ["-c"] };
}

function buildShellEnv(ctx: ExtensionContext, baseEnv: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...baseEnv };
  const sessionId = ctx.sessionManager.getSessionId();
  if (sessionId) env.PI_SESSION_ID = sessionId;
  const sessionFile = ctx.sessionManager.getSessionFile();
  if (sessionFile) env.PI_SESSION_FILE = sessionFile;
  if (ctx.cwd) env.PI_CWD = ctx.cwd;
  if (ctx.model?.provider && ctx.model?.id) {
    env.PI_PROVIDER = ctx.model.provider;
    env.PI_MODEL = ctx.model.id;
  }
  return env;
}

function killProcessTree(child: ChildProcess): void {
  const pid = child.pid;
  if (!pid) return;
  const send = (sig: NodeJS.Signals) => {
    try {
      if (process.platform !== "win32") process.kill(-pid, sig);
      else child.kill(sig);
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "ESRCH") throw err;
    }
  };
  send("SIGTERM");
  setTimeout(() => {
    if (child.exitCode === null && child.signalCode === null) send("SIGKILL");
  }, SIGKILL_GRACE_MS).unref();
}

function appendTail(current: string, chunk: string): string {
  const next = current + chunk;
  return next.length <= MAX_TAIL_CHARS ? next : next.slice(next.length - MAX_TAIL_CHARS);
}

function formatTaskNotification(task: ManagedTask): string {
  const kind = task.type === "monitor" ? "Monitor" : "Background command";
  let detail = "";
  if (task.exitCode !== null) detail = ` (exit code ${task.exitCode})`;
  else if (task.signal) detail = ` (signal ${task.signal})`;
  const tail = task.outputTail.trim();
  const lines = [
    "<task-notification>",
    `<task-id>${task.id}</task-id>`,
    `<task-type>${task.type}</task-type>`,
    `<status>${task.status}</status>`,
    `<summary>${kind} "${task.description}" ${task.status}${detail}</summary>`,
    `<output-file>${task.outputFile}</output-file>`,
    ...(tail ? [`<result>\n${tail}\n</result>`] : []),
    "</task-notification>",
  ];
  return lines.join("\n");
}

function formatMonitorEvent(task: ManagedTask, lines: string[]): string {
  const desc = task.description.replaceAll('"', "&quot;");
  return [
    `<monitor-event task-id="${task.id}" description="${desc}">`,
    ...lines,
    "</monitor-event>",
  ].join("\n");
}

const sessionIdOf = (ctx: ExtensionContext) => ctx.sessionManager.getSessionId() || "ephemeral";

export function createBackgroundBashExtension(
  options: BackgroundBashOptions = {},
): (pi: ExtensionAPI) => void {
  const monitorBatchMs = options.monitorBatchMs ?? DEFAULT_MONITOR_BATCH_MS;
  const tasksTempDir = options.tasksTempDir ?? join(tmpdir(), "pi-background-tasks");
  const baseEnv = options.env ?? process.env;

  return (pi: ExtensionAPI) => {
    const tasks = new Map<string, ManagedTask>();
    let shuttingDown = false;
    let registered = false;

    const ownedTask = (id: string, ctx: ExtensionContext) => {
      const task = tasks.get(id);
      return task && task.sessionId === sessionIdOf(ctx) ? task : undefined;
    };

    function flushMonitorLines(task: ManagedTask, forcePartial = false): void {
      if (task.monitorFlushHandle) {
        clearTimeout(task.monitorFlushHandle);
        task.monitorFlushHandle = null;
      }
      if (forcePartial && task.monitorLineBuffer) {
        const trailing = task.monitorLineBuffer.replace(/\r$/, "");
        task.monitorLineBuffer = "";
        if (trailing) task.monitorPendingLines.push(trailing);
      }
      if (!task.monitorPendingLines.length || task.suppressNotification || shuttingDown) {
        task.monitorPendingLines = [];
        return;
      }
      const lines = task.monitorPendingLines;
      task.monitorPendingLines = [];
      pi.sendMessage(
        {
          customType: "monitor-event",
          content: formatMonitorEvent(task, lines),
          display: true,
          details: { taskId: task.id, description: task.description, lines },
        },
        { deliverAs: "followUp", triggerTurn: true },
      );
    }

    function enqueueMonitorChunk(task: ManagedTask, text: string): void {
      task.monitorLineBuffer += text;
      for (;;) {
        const nl = task.monitorLineBuffer.indexOf("\n");
        if (nl < 0) break;
        const line = task.monitorLineBuffer.slice(0, nl).replace(/\r$/, "");
        task.monitorLineBuffer = task.monitorLineBuffer.slice(nl + 1);
        if (line) task.monitorPendingLines.push(line);
      }
      if (!task.monitorPendingLines.length) return;
      if (monitorBatchMs <= 0) return flushMonitorLines(task);
      if (!task.monitorFlushHandle) {
        task.monitorFlushHandle = setTimeout(() => flushMonitorLines(task), monitorBatchMs);
        task.monitorFlushHandle.unref();
      }
    }

    function stopTask(task: ManagedTask): void {
      task.suppressNotification = true;
      if (task.timeoutHandle) clearTimeout(task.timeoutHandle);
      if (task.monitorFlushHandle) clearTimeout(task.monitorFlushHandle);
      task.timeoutHandle = task.monitorFlushHandle = null;
      task.monitorPendingLines = [];
      if (task.status === "running") {
        task.status = "stopped";
        killProcessTree(task.child);
        task.resolveDone();
      }
    }

    function spawnTask(
      type: "shell" | "monitor",
      command: string,
      description: string,
      timeoutMs: number | undefined,
      ctx: ExtensionContext,
    ): ManagedTask {
      mkdirSync(tasksTempDir, { recursive: true });
      const id = `${type === "monitor" ? "mon" : "bg"}-${randomBytes(4).toString("hex")}`;
      const outputFile = join(tasksTempDir, `${id}.log`);
      const { shell, args } = resolveShell();
      const stream = createWriteStream(outputFile, { flags: "a" });
      stream.on("error", () => {});
      const child = spawn(shell, [...args, command], {
        cwd: ctx.cwd,
        detached: process.platform !== "win32",
        env: buildShellEnv(ctx, baseEnv),
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
      });

      let resolveDone = () => {};
      const done = new Promise<void>((resolve) => {
        resolveDone = resolve;
      });
      const task: ManagedTask = {
        id,
        sessionId: sessionIdOf(ctx),
        type,
        description,
        outputFile,
        child,
        status: "running",
        exitCode: null,
        signal: null,
        outputTail: "",
        timeoutHandle: null,
        monitorFlushHandle: null,
        monitorLineBuffer: "",
        monitorPendingLines: [],
        suppressNotification: false,
        done,
        resolveDone,
      };
      tasks.set(id, task);

      child.stdout?.on("data", (chunk: Buffer) => {
        const text = chunk.toString("utf8");
        stream.write(chunk);
        task.outputTail = appendTail(task.outputTail, text);
        if (task.type === "monitor") enqueueMonitorChunk(task, text);
      });
      child.stderr?.on("data", (chunk: Buffer) => {
        stream.write(chunk);
        task.outputTail = appendTail(task.outputTail, chunk.toString("utf8"));
      });
      if (timeoutMs !== undefined && timeoutMs > 0) {
        task.timeoutHandle = setTimeout(() => {
          if (task.status !== "running") return;
          task.status = "timed_out";
          killProcessTree(child);
        }, Math.min(timeoutMs, MAX_TIMEOUT_MS));
        task.timeoutHandle.unref();
      }

      let finalized = false;
      const finalize = (code: number | null, sig: NodeJS.Signals | null, errMessage?: string) => {
        if (finalized) return;
        finalized = true;
        if (task.timeoutHandle) {
          clearTimeout(task.timeoutHandle);
          task.timeoutHandle = null;
        }
        if (errMessage) {
          task.outputTail = appendTail(task.outputTail, `${errMessage}\n`);
          stream.write(`${errMessage}\n`);
        }
        if (task.type === "monitor") flushMonitorLines(task, true);
        stream.end();
        task.exitCode = code;
        task.signal = sig;
        if (task.status === "running") task.status = code === 0 ? "completed" : "failed";
        task.resolveDone();
        if (!task.suppressNotification && !shuttingDown) {
          pi.sendMessage(
            {
              customType: "task-notification",
              content: formatTaskNotification(task),
              display: true,
              details: {
                taskId: task.id,
                type: task.type,
                status: task.status,
                exitCode: task.exitCode,
                signal: task.signal,
                outputFile: task.outputFile,
              },
            },
            { deliverAs: "followUp", triggerTurn: true },
          );
        }
      };
      child.once("error", (err) => finalize(1, null, err.message));
      child.once("close", (code, sig) => finalize(code, sig));
      return task;
    }

    function registerTools(): void {
      pi.registerTool({
        name: "BashBackground",
        label: "Background Bash",
        description:
          "Run a shell command asynchronously in the background and wake the session on exit. " +
          "Read output with TaskOutput or stop it with TaskStop.",
        promptSnippet: "Run a shell command asynchronously in the background with exit wake",
        promptGuidelines: [
          "Use bash for foreground commands; use BashBackground for background commands.",
        ],
        parameters: Type.Object({
          command: Type.String({ description: "Shell command to run in the background" }),
          timeout: Type.Optional(Type.Number({ description: "Timeout in seconds" })),
          description: Type.Optional(Type.String({ description: "Short task description" })),
        }),
        async execute(_id, params, _signal, _onUpdate, ctx) {
          const timeoutMs = isValidTimeout(params.timeout) ? params.timeout * 1000 : undefined;
          const desc = params.description?.trim() || params.command.slice(0, 80);
          const task = spawnTask("shell", params.command, desc, timeoutMs, ctx);
          const text =
            `Command running in background with ID: ${task.id}\n` +
            `Output file: ${task.outputFile}\n` +
            "You will be notified on exit. Use TaskOutput to read output or TaskStop to stop it.";
          return toolReply(text, {
            taskId: task.id,
            status: task.status,
            outputFile: task.outputFile,
            pid: task.child.pid,
          });
        },
      });

      pi.registerTool({
        name: "Monitor",
        label: "Monitor",
        description:
          "Run a background shell command whose stdout lines wake the session as monitor events.",
        promptSnippet: "Stream stdout lines from a background command as wake notifications",
        parameters: Type.Object({
          command: Type.String({ description: "Shell command emitting events on stdout" }),
          description: Type.String({ description: "Short description of what is monitored" }),
          timeout_ms: Type.Optional(Type.Number({ description: "Timeout in ms (default 300s)" })),
          persistent: Type.Optional(Type.Boolean({ description: "Run without timeout" })),
        }),
        async execute(_id, params, _signal, _onUpdate, ctx) {
          const fallback = isValidTimeout(params.timeout_ms)
            ? params.timeout_ms
            : DEFAULT_MONITOR_TIMEOUT_MS;
          const timeoutMs = params.persistent ? undefined : fallback;
          const task = spawnTask("monitor", params.command, params.description, timeoutMs, ctx);
          const text =
            `Monitor started with ID: ${task.id}\n` +
            `Description: ${task.description}\n` +
            `Output file: ${task.outputFile}\n` +
            "Each stdout line wakes the session. Use TaskStop to stop monitoring.";
          return toolReply(text, {
            taskId: task.id,
            status: task.status,
            outputFile: task.outputFile,
            pid: task.child.pid,
          });
        },
      });

      pi.registerTool({
        name: "TaskOutput",
        label: "Task Output",
        description: "Read the status and output of an owned background bash or Monitor task.",
        promptSnippet: "Read status and output of an owned background bash or Monitor task",
        annotations: { readOnlyHint: true },
        parameters: Type.Object({
          task_id: Type.String({ description: "Background task or monitor ID" }),
          block: Type.Optional(Type.Boolean({ description: "Wait until exit (default true)" })),
          timeout: Type.Optional(Type.Number({ description: "Max wait in ms (default 30000)" })),
        }),
        async execute(_id, params, signal, _onUpdate, ctx) {
          const task = ownedTask(params.task_id, ctx);
          if (!task) {
            return toolReply(
              `No task found with ID: ${params.task_id}`,
              { taskId: params.task_id, found: false },
              true,
            );
          }
          if (params.block !== false && task.status === "running") {
            const waitMs = isValidTimeout(params.timeout, true)
              ? params.timeout
              : DEFAULT_TASK_OUTPUT_TIMEOUT_MS;
            await new Promise<void>((resolveWait) => {
              let settled = false;
              const finish = () => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                signal?.removeEventListener("abort", finish);
                resolveWait();
              };
              const timer = setTimeout(finish, Math.min(waitMs, MAX_TIMEOUT_MS));
              timer.unref();
              signal?.addEventListener("abort", finish, { once: true });
              void task.done.then(finish);
            });
          }
          const header = [
            `Task ${task.id} (${task.type}): ${task.status}`,
            `Description: ${task.description}`,
            ...(task.exitCode !== null ? [`Exit code: ${task.exitCode}`] : []),
            `Output file: ${task.outputFile}`,
          ].join("\n");
          return toolReply(`${header}\n\n${task.outputTail.trim() || "(no output yet)"}`, {
            taskId: task.id,
            status: task.status,
            exitCode: task.exitCode,
            outputFile: task.outputFile,
          });
        },
      });

      pi.registerTool({
        name: "TaskStop",
        label: "Stop Task",
        description: "Stop an owned running background bash command or Monitor task.",
        promptSnippet: "Stop an owned running background bash or Monitor task",
        parameters: Type.Object({
          task_id: Type.String({ description: "Owned task or monitor ID to stop" }),
        }),
        async execute(_id, params, _signal, _onUpdate, ctx) {
          const task = ownedTask(params.task_id, ctx);
          if (!task) {
            return toolReply(
              `No task found with ID: ${params.task_id}`,
              { taskId: params.task_id, found: false },
              true,
            );
          }
          stopTask(task);
          return toolReply(`Stopped task ${task.id} (${task.description}).`, {
            taskId: task.id,
            status: task.status,
          });
        },
      });
    }

    pi.on("session_start", (_event, ctx) => {
      if (!isHumanTuiSession(ctx.mode, baseEnv)) return;
      shuttingDown = false;
      if (!registered) {
        registerTools();
        registered = true;
      }
    });

    pi.on("session_shutdown", () => {
      shuttingDown = true;
      for (const task of tasks.values()) stopTask(task);
      tasks.clear();
    });
  };
}

export default function backgroundBashExtension(pi: ExtensionAPI): void {
  createBackgroundBashExtension()(pi);
}
