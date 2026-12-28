import assert from "node:assert/strict";
import { test } from "vitest";
import type { ExtensionAPI, ToolDefinition } from "@earendil-works/pi-coding-agent";
import askExtension from "../extensions/ask.ts";

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

interface SentMessage {
  message: {
    customType: string;
    content: string;
    display: boolean;
    details?: unknown;
  };
  options?: {
    deliverAs?: string;
    triggerTurn?: boolean;
  };
}

interface RecordedCall {
  kind: "select" | "input";
  title: string;
  options?: string[];
  signal?: AbortSignal;
  deferred: Deferred<string | undefined>;
}

function makeHarness(hasUI = true) {
  const handlers = new Map<string, Array<() => void>>();
  const sent: SentMessage[] = [];
  const calls: RecordedCall[] = [];
  let registered: ToolDefinition | undefined;

  const pi = {
    on(event: string, handler: () => void) {
      const list = handlers.get(event) ?? [];
      list.push(handler);
      handlers.set(event, list);
      return () => {};
    },
    registerTool(tool: ToolDefinition) {
      registered = tool;
    },
    sendMessage(message: SentMessage["message"], options?: SentMessage["options"]) {
      sent.push({ message, options });
    },
  };

  askExtension(pi as unknown as ExtensionAPI);
  assert.ok(registered, "ask tool was not registered");

  const ctx = {
    hasUI,
    ui: {
      select(title: string, options: string[], opts?: { signal?: AbortSignal }) {
        const d = deferred<string | undefined>();
        calls.push({ kind: "select", title, options, signal: opts?.signal, deferred: d });
        return d.promise;
      },
      input(title: string, _placeholder?: string, opts?: { signal?: AbortSignal }) {
        const d = deferred<string | undefined>();
        calls.push({ kind: "input", title, signal: opts?.signal, deferred: d });
        return d.promise;
      },
    },
  };

  const emit = (event: string) => {
    for (const handler of handlers.get(event) ?? []) handler();
  };

  return { tool: registered, ctx, sent, calls, emit };
}

test("select returns asked without awaiting and delivers late answer as followUp", async () => {
  const { tool, ctx, sent, calls } = makeHarness();
  const toolAbort = new AbortController();
  const result = await tool.execute(
    "call-1",
    { question: "Output format?", options: ["json", "csv"] },
    toolAbort.signal,
    undefined,
    ctx as never,
  );

  assert.deepEqual(result.content, [{ type: "text", text: "asked" }]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].kind, "select");
  assert.deepEqual(calls[0].options, ["json", "csv"]);
  assert.notEqual(calls[0].signal, toolAbort.signal);
  assert.equal(sent.length, 0);

  toolAbort.abort();
  assert.equal(calls[0].signal?.aborted, false);

  calls[0].deferred.resolve("csv");
  await Promise.resolve();

  assert.equal(sent.length, 1);
  assert.equal(sent[0].message.customType, "ask-answer");
  assert.equal(sent[0].message.content, 'Answer to "Output format?": csv');
  assert.equal(sent[0].message.display, true);
  assert.deepEqual(sent[0].options, { deliverAs: "followUp", triggerTurn: true });
});

test("omitted or empty options uses input and handles concurrent out-of-order answers", async () => {
  const { tool, ctx, sent, calls } = makeHarness();
  await tool.execute("c1", { question: "Port?" }, undefined, undefined, ctx as never);
  await tool.execute("c2", { question: "Host?", options: [] }, undefined, undefined, ctx as never);

  assert.equal(calls.length, 2);
  assert.equal(calls[0].kind, "input");
  assert.equal(calls[1].kind, "input");

  calls[1].deferred.resolve(" 0.0.0.0 ");
  calls[0].deferred.resolve("8080");
  await Promise.resolve();

  assert.equal(sent.length, 2);
  assert.equal(sent[0].message.content, 'Answer to "Host?": 0.0.0.0');
  assert.equal(sent[1].message.content, 'Answer to "Port?": 8080');
});

test("dismissed or whitespace-only answer records dismissal without triggering a turn", async () => {
  const { tool, ctx, sent, calls } = makeHarness();
  await tool.execute("c1", { question: "Deploy now?", options: ["yes", "no"] }, undefined, undefined, ctx as never);
  await tool.execute("c2", { question: "Tag?" }, undefined, undefined, ctx as never);

  calls[0].deferred.resolve(undefined);
  calls[1].deferred.resolve("   ");
  await Promise.resolve();

  assert.equal(sent.length, 2);
  assert.equal(sent[0].message.content, 'Question dismissed: "Deploy now?"');
  assert.deepEqual(sent[0].options, { deliverAs: "followUp", triggerTurn: false });
  assert.equal(sent[1].message.content, 'Question dismissed: "Tag?"');
  assert.deepEqual(sent[1].options, { deliverAs: "followUp", triggerTurn: false });
});

test("session_shutdown aborts pending UI and drops late answers instead of calling stale pi", async () => {
  const { tool, ctx, sent, calls, emit } = makeHarness();
  await tool.execute("c1", { question: "Region?", options: ["us", "eu"] }, undefined, undefined, ctx as never);

  emit("session_shutdown");
  assert.equal(calls[0].signal?.aborted, true);

  calls[0].deferred.resolve("eu");
  await Promise.resolve();
  assert.equal(sent.length, 0);

  emit("session_start");
  await tool.execute("c2", { question: "Retry?" }, undefined, undefined, ctx as never);
  assert.equal(calls[1].signal?.aborted, false);
  calls[1].deferred.resolve("yes");
  await Promise.resolve();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].message.content, 'Answer to "Retry?": yes');
});

test("returns unavailable error when UI is absent without sending messages", async () => {
  const { tool, ctx, sent, calls } = makeHarness(false);
  const result = await tool.execute("c1", { question: "Mode?" }, undefined, undefined, ctx as never);

  assert.equal(calls.length, 0);
  assert.equal(sent.length, 0);
  assert.deepEqual(result.content, [{ type: "text", text: "Error: UI not available" }]);
});
