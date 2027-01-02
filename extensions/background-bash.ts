import { randomBytes } from "node:crypto";
import { closeSync, createWriteStream, fstatSync, mkdirSync, openSync, readSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  createLocalBashOperations,
  DEFAULT_MAX_BYTES,
  truncateTail,
  type ExtensionAPI,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

interface Task {
  description: string;
  controller: AbortController;
}

const bashOps = createLocalBashOperations();

function readTail(file: string): { text: string; truncated: boolean } {
  let fd: number | undefined;
  try {
    fd = openSync(file, "r");
    const { size } = fstatSync(fd);
    const start = Math.max(0, size - DEFAULT_MAX_BYTES);
    const buf = Buffer.allocUnsafe(size - start);
    const n = buf.length ? readSync(fd, buf, 0, buf.length, start) : 0;
    const raw = buf.subarray(0, n).toString("utf8");
    const { content, truncated } = truncateTail(start > 0 ? raw.replace(/^\uFFFD+/, "") : raw);
    return { text: content.trim(), truncated: start > 0 || truncated };
  } catch {
    return { text: "", truncated: false };
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
}

export default function backgroundBashExtension(
  pi: ExtensionAPI,
  tasksTempDir = join(tmpdir(), "pi-background-tasks"),
): void {
  const tasks = new Map<string, Task>();
  let shuttingDown = false;

  pi.on("session_start", (_event, ctx) => {
    if (ctx.mode !== "tui") return;
    shuttingDown = false;

    pi.registerTool({
      name: "BashBackground",
      label: "Background Bash",
      description:
        "Run a background shell command (watch via a command that exits) and wake once on exit.",
      promptSnippet: "Run a background shell command with one wake on exit",
      promptGuidelines: [
        "Use bash for foreground commands; use BashBackground for background commands or waits.",
      ],
      parameters: Type.Object({
        command: Type.String({ description: "Shell command to run in the background" }),
        description: Type.Optional(Type.String({ description: "Short task description" })),
      }),
      async execute(_id, params, _signal, _onUpdate, ctx) {
        mkdirSync(tasksTempDir, { recursive: true, mode: 0o700 });
        const id = `bg-${randomBytes(4).toString("hex")}`;
        const outputFile = join(tasksTempDir, `${id}.log`);
        const stream = createWriteStream(outputFile, { fd: openSync(outputFile, "wx", 0o600) });
        stream.on("error", () => {});
        const closed = new Promise<void>((resolve) => stream.once("close", resolve));
        const description = params.description?.trim() || params.command.slice(0, 80);
        const controller = new AbortController();
        tasks.set(id, { description, controller });

        const finish = async (exitCode: number | null, error?: string) => {
          tasks.delete(id);
          if (stream.writable) {
            if (error && !controller.signal.aborted && !shuttingDown) stream.write(`${error}\n`);
            stream.end();
          }
          await closed;
          if (controller.signal.aborted || shuttingDown) return;
          const { text, truncated } = readTail(outputFile);
          const status = !error && exitCode === 0 ? "completed" : "failed";
          const detail = error ? `: ${error}` : exitCode !== null ? ` (exit ${exitCode})` : "";
          const head = `Background command ${id} (${description}) ${status}${detail}`;
          const out = `Output: ${outputFile}${truncated ? " [truncated]" : ""}`;
          pi.sendMessage(
            {
              customType: "background-bash",
              content: text ? `${head}\n${out}\n\n${text}` : `${head}\n${out}`,
              display: true,
              details: { taskId: id, exitCode, outputFile },
            },
            { deliverAs: "followUp", triggerTurn: true },
          );
        };

        const run = bashOps.exec(params.command, ctx.cwd, {
          signal: controller.signal,
          onData: (chunk) => stream.writable && stream.write(chunk),
        });
        void run.then(
          ({ exitCode }) => finish(exitCode),
          (err) => finish(null, err instanceof Error ? err.message : String(err)),
        );

        const text = `Started ${id}\nOutput: ${outputFile}\nRead the output file or call TaskStop.`;
        return { content: [{ type: "text", text }], details: { taskId: id, outputFile } };
      },
    });

    pi.registerTool({
      name: "TaskStop",
      label: "Stop Task",
      description: "Stop a running background command started in this session.",
      promptSnippet: "Stop a running background command from this session",
      parameters: Type.Object({
        task_id: Type.String({ description: "Task ID returned by BashBackground" }),
      }),
      async execute(_id, { task_id }) {
        const task = tasks.get(task_id);
        if (!task) {
          return {
            content: [{ type: "text", text: `No running task found: ${task_id}` }],
            details: { taskId: task_id, stopped: false },
            isError: true,
          };
        }
        tasks.delete(task_id);
        task.controller.abort();
        return {
          content: [{ type: "text", text: `Stopped ${task_id} (${task.description})` }],
          details: { taskId: task_id, stopped: true },
        };
      },
    });
  });

  pi.on("session_shutdown", () => {
    shuttingDown = true;
    for (const { controller } of tasks.values()) controller.abort();
    tasks.clear();
  });
}
