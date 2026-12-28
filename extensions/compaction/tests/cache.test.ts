import type { SessionEntry } from "@earendil-works/pi-coding-agent";
import { describe, expect, it } from "vitest";
import {
  applySoftClear,
  clearedMarker,
  isCacheLapsed,
  promptCacheTtlMs,
  SOFT_CLEAR_KEEP,
} from "../index.ts";
import {
  makeAssistant,
  makeModel,
  makeProjection,
  makeToolResult,
  makeUsage,
  msgEntry,
  projected,
} from "./fixtures.ts";

describe("promptCacheTtlMs", () => {
  it("uses model promptCache tier when declared and falls back by api", () => {
    const withTier = makeModel({ promptCache: { short: 120, long: 1_800 } });
    expect(promptCacheTtlMs(withTier, 0)).toBe(120_000);
    expect(promptCacheTtlMs(withTier, 500)).toBe(1_800_000);

    const anthropic = makeModel({ api: "anthropic-messages" });
    expect(promptCacheTtlMs(anthropic, 0)).toBe(300_000);
    expect(promptCacheTtlMs(anthropic, 1)).toBe(3_600_000);

    const other = makeModel({ api: "openai-responses" });
    expect(promptCacheTtlMs(other, 0)).toBe(1_800_000);
  });
});

describe("isCacheLapsed", () => {
  const model = makeModel();

  it("checks elapsed time from assistant end and respects 1h retention", () => {
    const shortMsg = msgEntry(
      "a1",
      makeAssistant([{ type: "text", text: "ok" }], { timestamp: 10_000, durationMs: 2_000 }),
    );
    expect(isCacheLapsed([shortMsg], model, 12_000 + 299_999)).toBe(false);
    expect(isCacheLapsed([shortMsg], model, 12_000 + 300_000)).toBe(true);

    const longMsg = msgEntry(
      "a2",
      makeAssistant([{ type: "text", text: "ok" }], {
        timestamp: 10_000,
        usage: makeUsage({ cacheWrite1h: 500 }),
      }),
    );
    expect(isCacheLapsed([longMsg], model, 10_000 + 300_000)).toBe(false);
    expect(isCacheLapsed([longMsg], model, 10_000 + 3_600_000)).toBe(true);
  });

  it("resets at compaction, skips errored assistants, and honors cache_warm usage", () => {
    const old = msgEntry("a1", makeAssistant([{ type: "text", text: "ok" }], { timestamp: 1_000 }));
    const compacted: SessionEntry = {
      type: "compaction",
      id: "c1",
      parentId: "a1",
      timestamp: new Date(2_000).toISOString(),
      summary: "sum",
      firstKeptEntryId: "a1",
      tokensBefore: 10_000,
    };
    expect(isCacheLapsed([old, compacted], model, 1_000_000)).toBe(false);

    const failed = msgEntry(
      "a2",
      makeAssistant([], { timestamp: 999_000, stopReason: "error" }),
      "a1",
    );
    expect(isCacheLapsed([old, failed], model, 1_000_000)).toBe(true);

    const warm: SessionEntry = {
      type: "usage",
      id: "u1",
      parentId: "a1",
      timestamp: new Date(900_000).toISOString(),
      kind: "cache_warm",
      provider: "anthropic",
      model: "test-model",
      usage: makeUsage(),
    };
    expect(isCacheLapsed([old, warm], model, 1_000_000)).toBe(false);
    expect(isCacheLapsed([old, warm], model, 1_200_000)).toBe(true);
  });
});

describe("applySoftClear", () => {
  const model = makeModel();

  function buildToolSession(count: number, charsEach: number, assistantTs: number) {
    const branch: SessionEntry[] = [];
    const projEntries = [];
    for (let i = 0; i < count; i++) {
      const tr = makeToolResult(`call_${i}`, "x".repeat(charsEach));
      const e = msgEntry(`tr_${i}`, tr);
      branch.push(e);
      projEntries.push(projected(e, [tr]));
    }
    const last = msgEntry(
      "asst",
      makeAssistant([{ type: "text", text: "done" }], { timestamp: assistantTs }),
    );
    branch.push(last);
    projEntries.push(projected(last, [last.message]));
    return { branch, projection: makeProjection(projEntries) };
  }

  it("never modifies messages while cache is warm", () => {
    const { branch, projection } = buildToolSession(SOFT_CLEAR_KEEP + 3, 12_000, 100_000);
    const cleared = new Set<string>();
    const out = applySoftClear(projection.messages, projection, branch, model, cleared, 150_000);
    expect(out).toBeUndefined();
    expect(cleared.size).toBe(0);
  });

  it("clears only older tool results above 5k floor on lapse and keeps cleared ids sticky", () => {
    const small = buildToolSession(SOFT_CLEAR_KEEP + 2, 1_000, 1_000);
    const smallCleared = new Set<string>();
    expect(
      applySoftClear(
        small.projection.messages,
        small.projection,
        small.branch,
        model,
        smallCleared,
        500_000,
      ),
    ).toBeUndefined();

    const big = buildToolSession(SOFT_CLEAR_KEEP + 2, 12_000, 1_000);
    const cleared = new Set<string>();
    const out = applySoftClear(
      big.projection.messages,
      big.projection,
      big.branch,
      model,
      cleared,
      500_000,
    );
    expect(out).toBeDefined();
    expect([...cleared]).toEqual(["tr_0", "tr_1"]);
    const m0 = out![0];
    expect(m0.role).toBe("toolResult");
    if (m0.role === "toolResult") {
      expect(m0.content).toEqual([{ type: "text", text: clearedMarker(big.branch[0]) }]);
    }
    const kept = out![2];
    expect(kept).toBe(big.projection.messages[2]);

    const warmAgain = applySoftClear(
      big.projection.messages,
      big.projection,
      big.branch,
      model,
      cleared,
      2_000,
    );
    expect(warmAgain).toBeDefined();
    expect(warmAgain![0]).not.toBe(big.projection.messages[0]);
  });
});
