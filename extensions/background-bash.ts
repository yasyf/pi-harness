import { randomBytes } from "node:crypto";
import { createWriteStream, mkdirSync, openSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  createLocalBashOperations,
  DEFAULT_MAX_BYTES,
  DEFAULT_MAX_LINES,
  truncateTail,
  type ExtensionAPI,
  type ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const CCU_ENV_VARS = ["CCU_RUN", "CCU_RUN_FILE", "HOOKS_CCU_RUN", "HOOKS_CCU"] as const;

type TaskKind = "background" | "monitor";

interface RunningTask {
  id: string;
  sessionId: string;
  label: string;
  description: string;
  outputFile: string;
  controller: AbortController;
  stopped: boolean;
}

export interface BackgroundBashOptions {
  tasksTempDir?: string;
  env?: NodeJS.ProcessEnv;
}

const TASK_PARAMS = Type.Object({
  command: Type.String({ description: "Shell command to run in the background" }),
  description: Type.Optional(Type.String({ description: "Short task description" })),
});

const STOP_PARAMS = Type.Object({
  task_id: Type.String({ description: "Task ID returned by BashBackground or Monitor" }),
});

export function isHumanTuiSession(
  mode: ExtensionContext["mode"],
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  return mode === "tui" && CCU_ENV_VARS.every((key) => !env[key]?.trim());
}

const sessionIdOf = (ctx: ExtensionContext) => ctx.sessionManager.getSessionId() || "ephemeral";

function formatWake(
  task: RunningTask,
  exitCode: number | null,
  tail: string,
  totalBytes: number,
  error?: string,
): string {
  const status = !error && exitCode === 0 ? "completed" : "failed";
  let detail = "";
  if (error) detail = `: ${error}`;
  else if (exitCode !== null) detail = ` (exit ${exitCode})`;
  const { content, truncated } = truncateTail(tail, {
    maxLines: DEFAULT_MAX_LINES,
    maxBytes: DEFAULT_MAX_BYTES,
  });
  const body = content.trim();
  const truncNote = truncated || totalBytes > DEFAULT_MAX_BYTES ? " [truncated]" : "";
  return [
    `${task.label} ${task.id} (${task.description}) ${status}${detail}`,
    `Output: ${task.outputFile}${truncNote}`,
    ...(body ? ["", body] : []),
  ].join("\n");
}

export function createBackgroundBashExtension(
  options: BackgroundBashOptions = {},
): (pi: ExtensionAPI) => void {
  const tasksTempDir = options.tasksTempDir ?? join(tmpdir(), "pi-background-tasks");
  const baseEnv = options.env ?? process.env;
  const bashOps = createLocalBashOperations();

  return (pi: ExtensionAPI) => {
    const tasks = new Map<string, RunningTask>();
    let shuttingDown = false;
    let registered = false;

    function startTask(
      kind: TaskKind,
      command: string,
      description: string | undefined,
      ctx: ExtensionContext,
    ) {
      mkdirSync(tasksTempDir, { recursive: true });
      const label = kind === "monitor" ? "Monitor" : "Background command";
      const id = `${kind === "monitor" ? "mon" : "bg"}-${randomBytes(4).toString("hex")}`;
      const outputFile = join(tasksTempDir, `${id}.log`);
      const stream = createWriteStream(outputFile, { fd: openSync(outputFile, "wx", 0o600) });
      stream.on("error", () => {});
      const closed = new Promise<void>((resolve) => stream.once("close", resolve));
      const controller = new AbortController();
      const task: RunningTask = {
        id,
        sessionId: sessionIdOf(ctx),
        label,
        description: description?.trim() || command.slice(0, 80),
        outputFile,
        controller,
        stopped: false,
      };
      tasks.set(id, task);

      const decoder = new TextDecoder();
      let tail = "";
      let totalBytes = 0;

      const finish = async (exitCode: number | null, error?: string) => {
        tasks.delete(id);
        if (error && !task.stopped && !shuttingDown) {
          if (stream.writable) stream.write(`${error}\n`);
          tail += `${error}\n`;
        }
        tail += decoder.decode();
        if (!stream.destroyed) stream.end();
        await closed;
        if (task.stopped || shuttingDown) return;
        pi.sendMessage(
          {
            customType: "background-bash",
            content: formatWake(task, exitCode, tail, totalBytes, error),
            display: true,
            details: { taskId: id, kind, exitCode, outputFile },
          },
          { deliverAs: "followUp", triggerTurn: true },
        );
      };

      const run = bashOps.exec(command, ctx.cwd, {
        signal: controller.signal,
        onData(chunk) {
          if (stream.writable) stream.write(chunk);
          totalBytes += chunk.length;
          tail += decoder.decode(chunk, { stream: true });
          if (tail.length > DEFAULT_MAX_BYTES * 2) tail = tail.slice(-DEFAULT_MAX_BYTES * 2);
        },
      });
      void run.then(
        ({ exitCode }) => finish(exitCode),
        (err) => finish(null, err instanceof Error ? err.message : String(err)),
      );

      const text = [
        `${label} started: ${id}`,
        `Output: ${outputFile}`,
        "Use read on the output file to inspect output, or TaskStop to stop it.",
      ].join("\n");
      return {
        content: [{ type: "text" as const, text }],
        details: { taskId: id, kind, outputFile },
      };
    }

    function registerTools(): void {
      pi.registerTool({
        name: "BashBackground",
        label: "Background Bash",
        description: "Run a shell command in the background and wake the session once on exit.",
        promptSnippet: "Run a shell command in the background with one wake on exit",
        promptGuidelines: [
          "Use bash for foreground commands; use BashBackground for background commands.",
        ],
        parameters: TASK_PARAMS,
        async execute(_id, params, _signal, _onUpdate, ctx) {
          return startTask("background", params.command, params.description, ctx);
        },
      });

      pi.registerTool({
        name: "Monitor",
        label: "Monitor",
        description: "Watch or wait for a condition in the background and wake once on exit.",
        promptSnippet: "Watch or wait for a condition in the background with one wake on exit",
        parameters: TASK_PARAMS,
        async execute(_id, params, _signal, _onUpdate, ctx) {
          return startTask("monitor", params.command, params.description, ctx);
        },
      });

      pi.registerTool({
        name: "TaskStop",
        label: "Stop Task",
        description: "Stop a running background command or monitor started in this session.",
        promptSnippet: "Stop a running background command or monitor from this session",
        parameters: STOP_PARAMS,
        async execute(_id, params, _signal, _onUpdate, ctx) {
          const task = tasks.get(params.task_id);
          if (!task || task.sessionId !== sessionIdOf(ctx)) {
            return {
              content: [{ type: "text", text: `No running task found: ${params.task_id}` }],
              details: { taskId: params.task_id, stopped: false },
              isError: true,
            };
          }
          task.stopped = true;
          tasks.delete(task.id);
          task.controller.abort();
          return {
            content: [{ type: "text", text: `Stopped ${task.id} (${task.description})` }],
            details: { taskId: task.id, stopped: true },
          };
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
      for (const task of tasks.values()) {
        task.stopped = true;
        task.controller.abort();
      }
      tasks.clear();
    });
  };
}

export default function backgroundBashExtension(pi: ExtensionAPI): void {
  createBackgroundBashExtension()(pi);
}
