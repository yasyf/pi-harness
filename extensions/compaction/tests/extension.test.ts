import type { AgentMessage } from "@earendil-works/pi-agent-core";
import type { Api, AssistantMessage, Model, ToolResultMessage } from "@earendil-works/pi-ai";
import {
  type CompactionSettings,
  DEFAULT_COMPACTION_SETTINGS,
  type ExtensionAPI,
  type ExtensionContext,
  type ExtensionToolContext,
  type SessionBoundaryDraft,
  type SessionEntry,
  type SessionProjection,
  type ToolDefinition,
  type TurnEndEvent,
  type TurnEndEventResult,
  type UsageRecord,
} from "@earendil-works/pi-coding-agent";
import { describe, expect, it } from "vitest";
import compactionExtension, { FORK_START_SHARE, type ForkStream } from "../index.ts";
import {
  makeAssistant,
  makeModel,
  makeProjection,
  makeToolResult,
  makeUsage,
  makeUser,
  msgEntry,
  projected,
} from "./fixtures.ts";

type Handler = (event: unknown, ctx: ExtensionContext) => unknown;

function okForkReply() {
  return makeAssistant(
    [{ type: "text", text: '[{"op":"clear","ids":["i2"]},{"op":"commit","summary":"done"}]' }],
    { usage: makeUsage({ input: 100, cacheRead: 12_000, cacheWrite: 200, output: 80 }) },
  );
}

function errForkReply(totalTokens = 500) {
  return makeAssistant([], {
    stopReason: "error",
    errorMessage: "provider error",
    usage: makeUsage({ input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens }),
  });
}

function createHarness(
  options: {
    model?: Model<Api>;
    compaction?: Partial<CompactionSettings>;
    replies?: Array<AssistantMessage | Error>;
    branch?: SessionEntry[];
    projection?: SessionProjection;
  } = {},
) {
  const handlers = new Map<string, Handler[]>();
  const tools = new Map<string, ToolDefinition<any, any>>();
  const appendedUsage: UsageRecord[] = [];
  const model = options.model ?? makeModel();
  const replies = [...(options.replies ?? [])];
  let streamCalls = 0;
  let usageTokens: number | null | undefined = 10_000;
  let compactionSettings: Partial<CompactionSettings> | undefined = options.compaction;

  const u1 = msgEntry("u1", makeUser("work on the task"));
  const a1 = msgEntry(
    "a1",
    makeAssistant([
      { type: "thinking", thinking: "plan", thinkingSignature: "sig_1" },
      { type: "toolCall", id: "tc1", name: "read", arguments: { path: "big.log" } },
    ]),
  );
  const tr1 = msgEntry("tr1", makeToolResult("tc1", "d".repeat(60_000)));
  const branch: SessionEntry[] = options.branch ?? [u1, a1, tr1];
  const entriesById = new Map<string, SessionEntry>(branch.map((e) => [e.id, e]));
  const projection =
    options.projection ??
    makeProjection([
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
      projected(tr1, [tr1.message]),
    ]);

  const pi = {
    on(event: string, handler: Handler) {
      const list = handlers.get(event) ?? [];
      list.push(handler);
      handlers.set(event, list);
      return () => {};
    },
    registerTool(tool: ToolDefinition<any, any>) {
      tools.set(tool.name, tool);
    },
    getSettings: () => ({ compaction: compactionSettings }),
    getThinkingLevel: () => "medium" as const,
    appendUsage(record: UsageRecord) {
      appendedUsage.push(record);
    },
  } as unknown as ExtensionAPI;

  compactionExtension(pi);

  const streamSimple: ForkStream = () => {
    streamCalls++;
    const next = replies.shift();
    if (next instanceof Error) return { result: async () => Promise.reject(next) };
    return { result: async () => next ?? okForkReply() };
  };

  const ctx = {
    model,
    signal: undefined,
    getContextUsage: () =>
      usageTokens === undefined
        ? undefined
        : {
            tokens: usageTokens,
            contextWindow: model.contextWindow,
            percent: usageTokens === null ? null : (usageTokens / model.contextWindow) * 100,
          },
    sessionManager: {
      buildSessionProjection: () => projection,
      getBranch: () => branch,
      getEntry: (id: string) => entriesById.get(id),
      getSessionId: () => "sess_1",
    },
    modelRegistry: {
      find: () => model,
      streamSimple,
    },
  } as unknown as ExtensionToolContext;

  const emit = async (event: string, payload: unknown) => {
    let out: unknown;
    for (const fn of handlers.get(event) ?? []) {
      out = await fn(payload, ctx);
    }
    return out;
  };

  const captureSystem = async () => {
    const messages: AgentMessage[] = [
      { role: "system", content: "s".repeat(1_000), timestamp: 1_000 },
      u1.message,
    ];
    await emit("context_with_system", { type: "context_with_system", messages });
  };

  const runTurnEnd = async (
    overrides: {
      outcome?: TurnEndEvent["outcome"];
      toolResults?: ToolResultMessage[];
      entries?: SessionBoundaryDraft[];
      continue?: boolean;
      canContinue?: boolean;
      message?: AgentMessage;
    } = {},
  ) => {
    const event: TurnEndEvent = {
      type: "turn_end",
      turnIndex: 1,
      message: overrides.message ?? a1.message,
      toolResults: overrides.toolResults ?? [],
      messageEntryId: "a1",
      toolResultEntryIds: [],
      entries: overrides.entries ?? [],
      continue: overrides.continue ?? false,
      outcome: overrides.outcome ?? "completed",
      context: {
        contextEntries: projection.entries,
        contextMessages: projection.messages,
        llmMessages: [],
        pendingMessages: [],
        canContinue: overrides.canContinue ?? false,
      },
    };
    return (await emit("turn_end", event)) as TurnEndEventResult | undefined;
  };

  const callTool = async (name: string, params: Record<string, unknown> = {}) => {
    const tool = tools.get(name);
    if (!tool) throw new Error(`missing tool ${name}`);
    return await tool.execute("call_1", params, undefined, undefined, ctx);
  };

  return {
    appendedUsage,
    captureSystem,
    callTool,
    emit,
    runTurnEnd,
    setUsage: (tokens: number | null | undefined) => {
      usageTokens = tokens;
    },
    setCompaction: (cfg: Partial<CompactionSettings> | undefined) => {
      compactionSettings = cfg;
    },
    getStreamCalls: () => streamCalls,
  };
}

const reminderOnly = async (res: Promise<TurnEndEventResult | undefined>) =>
  (await res)?.entries?.map((e) => e.type).join() === "custom_message";

describe("compactionExtension turn_end decisions", () => {
  it("checks threshold, enabled, modelOverrides, null usage, and outcome", async () => {
    const h = createHarness();
    await h.captureSystem();
    const floor = 200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens;
    const threshold = Math.floor(floor * FORK_START_SHARE);

    h.setUsage(threshold - 1);
    expect(await reminderOnly(h.runTurnEnd())).toBe(true);
    expect(h.getStreamCalls()).toBe(0);

    h.setUsage(undefined);
    expect(await h.runTurnEnd()).toBeUndefined();
    h.setUsage(null);
    expect(await h.runTurnEnd()).toBeUndefined();

    h.setUsage(threshold);
    expect(await h.runTurnEnd({ outcome: "aborted" })).toBeUndefined();
    expect(h.getStreamCalls()).toBe(0);

    h.setCompaction({ enabled: false });
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(0);

    h.setCompaction({
      enabled: true,
      modelOverrides: { "anthropic/test-model": { reserveTokens: 100_000 } },
    });
    h.setUsage(Math.floor(100_000 * FORK_START_SHARE) - 1);
    expect(await h.runTurnEnd()).toBeUndefined();
    h.setUsage(Math.floor(100_000 * FORK_START_SHARE));
    const existing: SessionBoundaryDraft = {
      type: "custom",
      customType: "keep",
      data: { ok: true },
    };
    const res = await h.runTurnEnd({ entries: [existing], canContinue: true });
    expect(h.getStreamCalls()).toBe(1);
    expect(res?.continue).toBe(true);
    expect(res?.entries?.[0]).toEqual(existing);
    expect(res?.entries?.some((e) => e.type === "compaction")).toBe(true);
    expect(res?.entries?.some((e) => e.type === "context_edit")).toBe(true);

    const noCont = await h.runTurnEnd();
    expect(noCont?.continue).toBe(false);
    expect(noCont?.entries?.some((e) => e.type === "custom_message")).toBe(false);
  });

  it("runs on new_context_window below threshold and when auto is off", async () => {
    const h = createHarness({ compaction: { enabled: false } });
    await h.captureSystem();
    h.setUsage(20_000);

    const first = await h.callTool("new_context_window", { reason: "clean slate" });
    expect(first.isError).toBeUndefined();
    const dup = await h.callTool("new_context_window");
    expect(dup.isError).toBe(true);

    const res = await h.runTurnEnd({ toolResults: [makeToolResult("tc1", "ok")] });
    expect(h.getStreamCalls()).toBe(1);
    expect(res?.continue).toBe(true);
    expect(res?.entries?.some((e) => e.type === "compaction")).toBe(true);
    expect(res?.entries?.at(-1)).toEqual({
      type: "custom_message",
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
    });

    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);
  });

  it("requires min(20k, 15% of contextWindow) room for the fork", async () => {
    const h200 = createHarness({ model: makeModel({ contextWindow: 200_000 }) });
    await h200.captureSystem();
    h200.setUsage(180_001);
    expect(await h200.runTurnEnd()).toBeUndefined();
    expect(h200.getStreamCalls()).toBe(0);
    h200.setUsage(180_000);
    expect(await h200.runTurnEnd()).toBeDefined();
    expect(h200.getStreamCalls()).toBe(1);

    const h100 = createHarness({ model: makeModel({ contextWindow: 100_000 }) });
    await h100.captureSystem();
    h100.setUsage(85_001);
    expect(await h100.runTurnEnd()).toBeUndefined();
    expect(h100.getStreamCalls()).toBe(0);
    h100.setUsage(85_000);
    expect(await h100.runTurnEnd()).toBeDefined();
    expect(h100.getStreamCalls()).toBe(1);
  });

  it("suppresses failed-fork retries until re-crossing from below", async () => {
    const h = createHarness({ replies: [errForkReply(750), okForkReply()] });
    await h.captureSystem();
    const floor = 200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens;
    const threshold = Math.floor(floor * FORK_START_SHARE);

    h.setUsage(threshold);
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);
    expect(h.appendedUsage).toHaveLength(1);
    expect(h.appendedUsage[0].kind).toBe("compaction_fork");
    expect(h.appendedUsage[0].usage.totalTokens).toBe(750);

    h.setUsage(threshold + 2_000);
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);

    h.setUsage(threshold - 1);
    expect(await reminderOnly(h.runTurnEnd())).toBe(true);
    expect(h.getStreamCalls()).toBe(1);

    h.setUsage(threshold);
    const recovered = await h.runTurnEnd();
    expect(h.getStreamCalls()).toBe(2);
    expect(recovered?.entries?.some((e) => e.type === "compaction")).toBe(true);
  });

  it("skips zero-token usage logging and resets failure on session_compact", async () => {
    const h = createHarness({ replies: [new Error("boom"), okForkReply(), okForkReply()] });
    await h.captureSystem();
    const floor = 200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens;
    const threshold = Math.floor(floor * FORK_START_SHARE);

    h.setUsage(threshold);
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.appendedUsage).toHaveLength(0);

    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);

    await h.callTool("new_context_window");
    expect(await h.runTurnEnd()).toBeDefined();
    expect(h.getStreamCalls()).toBe(2);

    const h2 = createHarness({ replies: [new Error("boom"), okForkReply()] });
    await h2.captureSystem();
    h2.setUsage(threshold);
    expect(await h2.runTurnEnd()).toBeUndefined();
    await h2.emit("session_compact", { type: "session_compact" });
    const retried = await h2.runTurnEnd();
    expect(h2.getStreamCalls()).toBe(2);
    expect(retried?.entries?.some((e) => e.type === "compaction")).toBe(true);
  });

  it("keeps auto-threshold active after a below-threshold fork failure", async () => {
    const h = createHarness({ replies: [errForkReply(100), okForkReply()] });
    await h.captureSystem();
    const floor = 200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens;
    const threshold = Math.floor(floor * FORK_START_SHARE);

    h.setUsage(20_000);
    await h.callTool("new_context_window");
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);

    h.setUsage(threshold);
    const res = await h.runTurnEnd();
    expect(h.getStreamCalls()).toBe(2);
    expect(res?.entries?.some((e) => e.type === "compaction")).toBe(true);
  });
});

describe("compactionExtension context window reminders and maximum", () => {
  it("tells the model at each checkpoint once per window and never forks below the max", async () => {
    const h = createHarness();
    await h.captureSystem();
    const threshold = Math.floor((200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens) * 0.85);
    const texts: string[] = [];
    for (const share of [0.1, 0.25, 0.3, 0.5, 0.95, 0.99]) {
      h.setUsage(Math.ceil(threshold * share));
      for (const e of (await h.runTurnEnd())?.entries ?? []) {
        if (e.type === "custom_message") texts.push(String(e.content));
      }
    }
    expect(h.getStreamCalls()).toBe(0);
    expect(texts.map((t) => t.match(/is (\d+)% used/)?.[1])).toEqual(["25", "50", "95"]);
    expect(texts[0]).toContain("calling new_context_window");

    await h.emit("session_compact", { type: "session_compact" });
    h.setUsage(Math.ceil(threshold * 0.25));
    expect(await reminderOnly(h.runTurnEnd())).toBe(true);
  });

  it("forks once at PI_COMPACTION_MAX_TOKENS, capped by a smaller model's limit", async () => {
    process.env.PI_COMPACTION_MAX_TOKENS = "350000";
    try {
      const h = createHarness({ model: makeModel({ contextWindow: 1_000_000 }) });
      await h.captureSystem();
      h.setUsage(349_999);
      expect(await reminderOnly(h.runTurnEnd())).toBe(true);
      expect(h.getStreamCalls()).toBe(0);

      h.setUsage(350_000);
      await h.callTool("new_context_window");
      const res = await h.runTurnEnd({ toolResults: [makeToolResult("tc1", "ok")] });
      expect(h.getStreamCalls()).toBe(1);
      const comps = res?.entries?.filter((e) => e.type === "compaction") ?? [];
      expect(comps).toHaveLength(1);
      expect((comps[0].details as { target: number }).target).toBeLessThan(350_000 / 4);
      expect(res?.continue).toBe(true);

      const small = createHarness({ model: makeModel({ contextWindow: 200_000 }) });
      await small.captureSystem();
      const threshold = Math.floor((200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens) * 0.85);
      small.setUsage(threshold);
      expect((await small.runTurnEnd())?.entries?.some((e) => e.type === "compaction")).toBe(true);
    } finally {
      delete process.env.PI_COMPACTION_MAX_TOKENS;
    }
  });

  it("retries a failed fork past the max once the window grows a tenth of it", async () => {
    const h = createHarness({ replies: [errForkReply(), okForkReply()] });
    await h.captureSystem();
    const threshold = Math.floor((200_000 - DEFAULT_COMPACTION_SETTINGS.reserveTokens) * 0.85);
    h.setUsage(threshold);
    expect(await h.runTurnEnd()).toBeUndefined();
    h.setUsage(threshold + Math.ceil(threshold / 10) - 1);
    expect(await h.runTurnEnd()).toBeUndefined();
    expect(h.getStreamCalls()).toBe(1);
    h.setUsage(threshold + Math.ceil(threshold / 10));
    expect((await h.runTurnEnd())?.entries?.some((e) => e.type === "compaction")).toBe(true);
    expect(h.getStreamCalls()).toBe(2);
  });
});

describe("compactionExtension tools", () => {
  it("enforces the 5k growth gate and resets on session_start", async () => {
    const h = createHarness();
    await h.captureSystem();
    h.setUsage(160_000);

    const res = await h.runTurnEnd();
    const comp = res?.entries?.find((e) => e.type === "compaction");
    expect(comp?.type).toBe("compaction");
    const details =
      comp?.type === "compaction" ? (comp.details as { windowAfter?: number }) : undefined;
    const after = details?.windowAfter ?? 0;
    expect(after).toBeGreaterThan(0);

    h.setUsage(null);
    expect((await h.callTool("new_context_window")).isError).toBe(true);

    h.setUsage(after + 4_999);
    expect((await h.callTool("new_context_window")).isError).toBe(true);

    h.setUsage(after + 5_000);
    expect((await h.callTool("new_context_window")).isError).toBeUndefined();

    await h.emit("session_compact", { type: "session_compact" });
    h.setUsage(after + 5_000 + 4_999);
    expect((await h.callTool("new_context_window")).isError).toBe(true);
    h.setUsage(after + 5_000 + 5_000);
    expect((await h.callTool("new_context_window")).isError).toBeUndefined();

    await h.emit("session_start", { type: "session_start" });
    h.setUsage(100);
    expect((await h.callTool("new_context_window")).isError).toBeUndefined();
  });

  it("recalls entries with thinking and paginates via context_read", async () => {
    const h = createHarness();
    const missing = await h.callTool("context_read", { id: "nope" });
    expect(missing.isError).toBe(true);

    const assistant = await h.callTool("context_read", { id: "a1" });
    expect(assistant.isError).toBeUndefined();
    const [first] = assistant.content;
    expect(first.type).toBe("text");
    if (first.type === "text") {
      expect(first.text).toContain("<thinking>\nplan\n</thinking>");
    }

    const paged = await h.callTool("context_read", { id: "tr1", offset: 10, limit: 25 });
    const [slice] = paged.content;
    expect(slice.type).toBe("text");
    if (slice.type === "text") {
      expect(slice.text).toContain("[truncated at 35/60000 chars; pass offset=35]");
    }
  });

  it("reorders fork compactionSummary after kept pre-compaction turns on context", async () => {
    const u1 = msgEntry("u1", makeUser("do 18 items"));
    const a1 = msgEntry(
      "a1",
      makeAssistant([{ type: "toolCall", id: "tc1", name: "read", arguments: {} }]),
    );
    const tr1 = msgEntry("tr1", makeToolResult("tc1", "fact=1"));
    const comp: SessionEntry = {
      type: "compaction",
      id: "c1",
      parentId: "tr1",
      timestamp: new Date(4_000).toISOString(),
      summary: "Done 1/18",
      firstKeptEntryId: "u1",
      tokensBefore: 40_000,
      details: { mode: "fork" },
    };
    const cont: SessionEntry = {
      type: "custom_message",
      id: "m1",
      parentId: "c1",
      timestamp: new Date(4_001).toISOString(),
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
    };
    const sumMsg = {
      role: "compactionSummary" as const,
      summary: "Done 1/18",
      tokensBefore: 40_000,
      timestamp: 4_000,
    };
    const contMsg = {
      role: "custom" as const,
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
      timestamp: 4_001,
    };
    const projection = makeProjection([
      projected(comp, [sumMsg]),
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
      projected(tr1, [tr1.message]),
      projected(cont, [contMsg]),
    ]);
    const h = createHarness({ branch: [u1, a1, tr1, comp, cont], projection });
    const out = (await h.emit("context", { type: "context", messages: projection.messages })) as
      | { messages: AgentMessage[] }
      | undefined;
    expect(out?.messages).toEqual([u1.message, a1.message, tr1.message, sumMsg, contMsg]);
  });
});
