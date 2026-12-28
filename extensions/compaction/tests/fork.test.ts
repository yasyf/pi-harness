import type { AssistantMessage, Context, SimpleStreamOptions } from "@earendil-works/pi-ai";
import { describe, expect, it } from "vitest";
import {
  createDraft,
  FORK_MAX_GROWTH_TOKENS,
  FORK_MAX_ROUNDS,
  type ForkStream,
  parseForkCommands,
  runCompactionFork,
} from "../index.ts";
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

describe("parseForkCommands", () => {
  it("parses raw object, array, fenced JSON, and prose-wrapped JSON", () => {
    expect(parseForkCommands('{"op":"outline"}')).toEqual([{ op: "outline" }]);
    const fenced = '```json\n[{"op":"clear","ids":["i2"]},{"op":"commit","summary":"ok"}]\n```';
    expect(parseForkCommands(fenced)).toEqual([
      { op: "clear", ids: ["i2"] },
      { op: "commit", summary: "ok" },
    ]);
    expect(parseForkCommands('Here you go:\n{"op":"remove","ids":["i3"]}')).toEqual([
      { op: "remove", ids: ["i3"] },
    ]);
  });

  it("rejects empty, malformed, and schema-invalid commands", () => {
    expect(typeof parseForkCommands("no json here")).toBe("string");
    expect(typeof parseForkCommands("[]")).toBe("string");
    expect(typeof parseForkCommands('{"op":"clear","ids":[1]}')).toBe("string");
    expect(typeof parseForkCommands('{"op":"summarize","ids":["i1"]}')).toBe("string");
    expect(typeof parseForkCommands('{"op":"unknown"}')).toBe("string");
  });
});

function buildForkDraft() {
  const u1 = msgEntry("u1", makeUser("solve the task"));
  const a1 = msgEntry(
    "a1",
    makeAssistant([{ type: "toolCall", id: "tc1", name: "read", arguments: { path: "a" } }]),
  );
  const tr1 = msgEntry("tr1", makeToolResult("tc1", "d".repeat(60_000)));
  const proj = makeProjection([
    projected(u1, [u1.message]),
    projected(a1, [a1.message]),
    projected(tr1, [tr1.message]),
  ]);
  return createDraft(proj, 30_000, 1_500, 35_000, 5_000, new Set());
}

function scriptedStream(replies: AssistantMessage[]) {
  const seen: { context: Context; options?: SimpleStreamOptions }[] = [];
  let idx = 0;
  const stream: ForkStream = (_model, context, options) => {
    seen.push({ context: { messages: [...context.messages] }, options });
    const msg = replies[idx++];
    return { result: async () => msg };
  };
  return { stream, seen };
}

describe("runCompactionFork", () => {
  const model = makeModel();

  it("commits batched clear+commit in one round with cacheRead stats", async () => {
    const draft = buildForkDraft();
    const { stream, seen } = scriptedStream([
      makeAssistant(
        [{ type: "text", text: '[{"op":"clear","ids":["i2"]},{"op":"commit","summary":"done"}]' }],
        { usage: makeUsage({ input: 50, cacheRead: 25_000, cacheWrite: 500, output: 120 }) },
      ),
    ]);
    const out = await runCompactionFork(draft, model, [makeUser("base")], 50_000, stream, {
      sessionId: "s1",
    });
    expect(out.ok).toBe(true);
    if (out.ok) {
      expect(out.stats.rounds).toBe(1);
      expect(out.stats.cacheRead).toBe(25_000);
      expect(out.stats.windowAfter).toBeLessThanOrEqual(out.stats.target);
      expect(out.usage.cacheRead).toBe(25_000);
    }
    expect(seen[0].options?.disableContinuation).toBe(true);
  });

  it("refuses tool calls and recovers from parse and over-target errors", async () => {
    const draft = buildForkDraft();
    const { stream, seen } = scriptedStream([
      makeAssistant([{ type: "toolCall", id: "bad_tc", name: "read", arguments: {} }], {
        stopReason: "toolUse",
        usage: makeUsage({ cacheRead: 20_000, input: 100, cacheWrite: 100, output: 50 }),
      }),
      makeAssistant([{ type: "text", text: "not json" }], {
        usage: makeUsage({ cacheRead: 20_200, input: 50, cacheWrite: 50, output: 20 }),
      }),
      makeAssistant([{ type: "text", text: '{"op":"commit","summary":"too big"}' }], {
        usage: makeUsage({ cacheRead: 20_300, input: 50, cacheWrite: 50, output: 20 }),
      }),
      makeAssistant(
        [{ type: "text", text: '[{"op":"clear","ids":["i2"]},{"op":"commit","summary":"ready"}]' }],
        { usage: makeUsage({ cacheRead: 20_400, input: 50, cacheWrite: 50, output: 40 }) },
      ),
    ]);
    const out = await runCompactionFork(draft, model, [makeUser("base")], 50_000, stream, {});
    expect(out.ok).toBe(true);
    if (out.ok) {
      expect(out.stats.rounds).toBe(4);
      expect(out.stats.cacheRead).toBe(20_000);
    }
    const round2Msgs = seen[1].context.messages;
    const synth = round2Msgs.at(-1);
    expect(synth?.role).toBe("toolResult");
    if (synth?.role === "toolResult") {
      expect(synth.isError).toBe(true);
      expect(synth.toolCallId).toBe("bad_tc");
    }
  });

  it("stops on provider error, round cap, and growth cap while keeping usage", async () => {
    const errDraft = buildForkDraft();
    const errStream = scriptedStream([
      makeAssistant([], {
        stopReason: "error",
        errorMessage: "rate limited",
        usage: makeUsage({ totalTokens: 500 }),
      }),
    ]);
    const errOut = await runCompactionFork(errDraft, model, [], 50_000, errStream.stream, {});
    expect(errOut.ok).toBe(false);
    if (!errOut.ok) expect(errOut.reason).toContain("rate limited");
    expect(errOut.usage.totalTokens).toBe(500);

    const growthDraft = buildForkDraft();
    const growthStream = scriptedStream([
      makeAssistant([{ type: "text", text: '{"op":"outline"}' }], {
        usage: makeUsage({ input: 100, cacheRead: 10_000, cacheWrite: 0, output: 100 }),
      }),
      makeAssistant([{ type: "text", text: '{"op":"outline"}' }], {
        usage: makeUsage({
          input: FORK_MAX_GROWTH_TOKENS + 20_000,
          cacheRead: 10_000,
          cacheWrite: 0,
          output: 100,
        }),
      }),
    ]);
    const growthOut = await runCompactionFork(
      growthDraft,
      model,
      [],
      200_000,
      growthStream.stream,
      {},
    );
    expect(growthOut.ok).toBe(false);
    expect(growthStream.seen.length).toBe(2);

    const capDraft = buildForkDraft();
    const capStream = scriptedStream(
      Array.from({ length: FORK_MAX_ROUNDS }, () =>
        makeAssistant([{ type: "text", text: '{"op":"outline"}' }], {
          usage: makeUsage({ input: 100, cacheRead: 10_000, cacheWrite: 0, output: 20 }),
        }),
      ),
    );
    const capOut = await runCompactionFork(capDraft, model, [], 50_000, capStream.stream, {});
    expect(capOut.ok).toBe(false);
    expect(capStream.seen.length).toBe(FORK_MAX_ROUNDS);
  });
});
