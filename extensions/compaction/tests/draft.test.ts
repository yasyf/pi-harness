import type { SessionEntry } from "@earendil-works/pi-coding-agent";
import { describe, expect, it } from "vitest";
import {
  buildBoundaryDrafts,
  createDraft,
  formatEntryForRead,
  orderCompactedContext,
} from "../index.ts";
import {
  makeAssistant,
  makeProjection,
  makeToolResult,
  makeUsage,
  makeUser,
  msgEntry,
  projected,
} from "./fixtures.ts";

describe("createDraft and buildBoundaryDrafts", () => {
  it("groups tool calls, exposes entry_ids, and reads prior compaction system messages", () => {
    const priorComp: SessionEntry = {
      type: "compaction",
      id: "comp_0",
      parentId: null,
      timestamp: new Date(1_000).toISOString(),
      summary: "Earlier summary",
      firstKeptEntryId: "u1",
      tokensBefore: 50_000,
    };
    const u1 = msgEntry("u1", makeUser("old request " + "a".repeat(20_000)));
    const a1 = msgEntry(
      "a1",
      makeAssistant([
        { type: "thinking", thinking: "deep thought", thinkingSignature: "sig_1" },
        { type: "toolCall", id: "tc1", name: "read", arguments: { path: "big.log" } },
      ]),
    );
    const tr1 = msgEntry("tr1", makeToolResult("tc1", "line\n".repeat(4_000)));
    const u2 = msgEntry("u2", makeUser("latest request"));
    const a2 = msgEntry(
      "a2",
      makeAssistant([
        { type: "thinking", thinking: "final thought", thinkingSignature: "sig_2" },
        { type: "text", text: "working on it " + "b".repeat(12_000) },
      ]),
    );
    const proj = makeProjection([
      projected(priorComp, [
        { role: "system", content: "sys", timestamp: 1_000 },
        {
          role: "compactionSummary",
          summary: "Earlier summary",
          tokensBefore: 50_000,
          timestamp: 1_000,
        },
      ]),
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
      projected(tr1, [tr1.message]),
      projected(u2, [u2.message]),
      projected(a2, [a2.message]),
    ]);

    const draft = createDraft(proj, 40_000, 2_000, 50_000, 1_000, new Set());
    expect(draft.items.map((i) => [i.id, i.kind, i.locked])).toEqual([
      ["i1", "summary", false],
      ["i2", "user", false],
      ["i3", "tool", false],
      ["i4", "user", true],
      ["i5", "assistant", false],
    ]);

    const outline = draft.exec({ op: "outline" });
    expect("items" in outline).toBe(true);
    if ("items" in outline) {
      expect(outline.items[2].entry_ids).toEqual(["a1", "tr1"]);
    }

    expect(() => draft.exec({ op: "clear", ids: ["i1"] })).toThrow(/summarize it only/);
    expect(() => draft.exec({ op: "remove", ids: ["i2"] })).toThrow(/summarize it only/);
    expect(() => draft.exec({ op: "summarize", ids: ["i4"], summary: "x" })).toThrow(/locked/);
    expect(() => draft.exec({ op: "commit", summary: "too early" })).toThrow(/over target/);

    draft.exec({ op: "summarize", ids: ["i1"], summary: "Folded summary" });
    draft.exec({ op: "summarize", ids: ["i2"], summary: "Old req summary" });
    draft.exec({ op: "clear", ids: ["i3"] });
    draft.exec({ op: "summarize", ids: ["i5"], summary: "Work summary" });
    draft.exec({ op: "commit", summary: "New window summary" });

    const boundaries = buildBoundaryDrafts(draft, makeUsage(), { mode: "fork" }, true);
    const comp = boundaries[0];
    expect(comp.type).toBe("compaction");
    if (comp.type === "compaction") {
      expect(comp.summary).toBe("Folded summary\n\n---\n\nNew window summary");
      expect(comp.firstKeptEntryId).toBe("u1");
    }

    const a2Edit = boundaries.find((b) => b.type === "context_edit" && b.targetId === "a2");
    expect(a2Edit).toBeDefined();
    if (a2Edit?.type === "context_edit") {
      expect(a2Edit.replacement?.content).toEqual([
        { type: "thinking", thinking: "final thought", thinkingSignature: "sig_2" },
        { type: "text", text: '[summary; context_read("a2") returns raw]\nWork summary' },
      ]);
    }

    const tr1Edit = boundaries.find((b) => b.type === "context_edit" && b.targetId === "tr1");
    expect(tr1Edit?.type).toBe("context_edit");
    if (tr1Edit?.type === "context_edit") {
      expect(typeof tr1Edit.replacement?.content).toBe("string");
      expect(tr1Edit.replacement?.content).toContain('context_read("tr1")');
    }

    const tail = boundaries.at(-1);
    expect(tail).toEqual({
      type: "custom_message",
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
    });
  });

  it("emits Continue the turn from here after toolResult only when shouldContinue is true", () => {
    const u1 = msgEntry("u1", makeUser("req"));
    const a1 = msgEntry(
      "a1",
      makeAssistant([{ type: "toolCall", id: "tc1", name: "read", arguments: {} }]),
    );
    const tr1 = msgEntry("tr1", makeToolResult("tc1", "z".repeat(40_000)));
    const proj = makeProjection([
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
      projected(tr1, [tr1.message]),
    ]);
    const draft = createDraft(proj, 20_000, 1_000, 25_000, 5_000, new Set());
    draft.exec({ op: "clear", ids: ["i2"] });
    draft.exec({ op: "commit", summary: "ok" });

    const withContinue = buildBoundaryDrafts(draft, makeUsage(), {}, true);
    expect(withContinue.at(-1)).toEqual({
      type: "custom_message",
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
    });

    const withoutContinue = buildBoundaryDrafts(draft, makeUsage(), {}, false);
    expect(withoutContinue.some((b) => b.type === "custom_message")).toBe(false);
  });

  it("drops retained pure new_context_window pairs and keeps mixed tool pairs verbatim", () => {
    const u1 = msgEntry("u1", makeUser("do 18 items"));
    const aMix = msgEntry(
      "a_mix",
      makeAssistant([
        { type: "toolCall", id: "tc_r", name: "read", arguments: { path: "f3" } },
        { type: "toolCall", id: "tc_s1", name: "new_context_window", arguments: {} },
      ]),
    );
    const trRead = msgEntry("tr_r", makeToolResult("tc_r", "fact=VERBATIM_3"));
    const trSeal1 = msgEntry(
      "tr_s1",
      makeToolResult("tc_s1", "Context compaction scheduled at the end of this turn.", {
        toolName: "new_context_window",
      }),
    );
    const aPure = msgEntry(
      "a_pure",
      makeAssistant([
        { type: "thinking", thinking: "seal", thinkingSignature: "sig" },
        { type: "toolCall", id: "tc_s2", name: "new_context_window", arguments: {} },
      ]),
    );
    const trSeal2 = msgEntry(
      "tr_s2",
      makeToolResult("tc_s2", "Context compaction scheduled at the end of this turn.", {
        toolName: "new_context_window",
      }),
    );
    const proj = makeProjection([
      projected(u1, [u1.message]),
      projected(aMix, [aMix.message]),
      projected(trRead, [trRead.message]),
      projected(trSeal1, [trSeal1.message]),
      projected(aPure, [aPure.message]),
      projected(trSeal2, [trSeal2.message]),
    ]);
    const draft = createDraft(proj, 5_000, 500, 50_000, 5_000, new Set());
    draft.exec({ op: "commit", summary: "3/18 done" });

    const drafts = buildBoundaryDrafts(draft, makeUsage(), { mode: "fork" }, true);
    expect(drafts.find((b) => b.type === "context_edit" && b.targetId === "a_pure")).toEqual({
      type: "context_edit",
      targetId: "a_pure",
      replacement: null,
    });
    expect(drafts.find((b) => b.type === "context_edit" && b.targetId === "tr_s2")).toEqual({
      type: "context_edit",
      targetId: "tr_s2",
      replacement: null,
    });
    expect(drafts.find((b) => b.type === "context_edit" && b.targetId === "a_mix")).toBeUndefined();
    expect(drafts.find((b) => b.type === "context_edit" && b.targetId === "tr_r")).toBeUndefined();
    expect(drafts.find((b) => b.type === "context_edit" && b.targetId === "tr_s1")).toEqual({
      type: "context_edit",
      targetId: "tr_s1",
      replacement: { content: "Context compacted." },
    });
    expect(drafts.at(-1)).toEqual({
      type: "custom_message",
      customType: "compaction-continue",
      content: "Continue the turn from here.",
      display: false,
    });
  });

  it("drops trailing removed items and advances firstKeptEntryId past leading ones", () => {
    const a0 = msgEntry(
      "a0",
      makeAssistant([{ type: "text", text: "stale " + "q".repeat(20_000) }]),
    );
    const u1 = msgEntry("u1", makeUser("keep me"));
    const a1 = msgEntry(
      "a1",
      makeAssistant([{ type: "text", text: "drop " + "r".repeat(20_000) }]),
    );
    const proj = makeProjection([
      projected(a0, [a0.message]),
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
    ]);
    const draft = createDraft(proj, 25_000, 1_000, 30_000, 5_000, new Set());
    draft.exec({ op: "remove", ids: ["i1", "i3"] });
    draft.exec({ op: "commit", summary: "trimmed" });

    const boundaries = buildBoundaryDrafts(draft, makeUsage(), {}, false);
    const comp = boundaries[0];
    if (comp.type === "compaction") expect(comp.firstKeptEntryId).toBe("u1");
    expect(
      boundaries.find((b) => b.type === "context_edit" && b.targetId === "a0"),
    ).toBeUndefined();
    expect(boundaries.find((b) => b.type === "context_edit" && b.targetId === "a1")).toEqual({
      type: "context_edit",
      targetId: "a1",
      replacement: null,
    });
  });
});

describe("orderCompactedContext", () => {
  it("seals kept pre-compaction turns before fork summary and before resume/new turns", () => {
    const u1 = msgEntry("u1", makeUser("do 18 items"));
    const a1 = msgEntry(
      "a1",
      makeAssistant([{ type: "toolCall", id: "tc1", name: "read", arguments: { path: "f1" } }]),
    );
    const tr1 = msgEntry("tr1", makeToolResult("tc1", "VERBATIM_1"));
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
    const a2 = msgEntry(
      "a2",
      makeAssistant([{ type: "toolCall", id: "tc2", name: "read", arguments: { path: "f2" } }]),
    );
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
    const branch: SessionEntry[] = [u1, a1, tr1, comp, cont, a2];
    const proj = makeProjection([
      projected(comp, [sumMsg]),
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
      projected(tr1, [tr1.message]),
      projected(cont, [contMsg]),
      projected(a2, [a2.message]),
    ]);

    const ordered = orderCompactedContext(proj.messages, proj, branch);
    expect(ordered).toEqual([u1.message, a1.message, tr1.message, sumMsg, contMsg, a2.message]);

    const nonFork: SessionEntry = { ...comp, details: undefined };
    const nfProj = makeProjection([
      projected(nonFork, [sumMsg]),
      projected(u1, [u1.message]),
      projected(a1, [a1.message]),
    ]);
    expect(orderCompactedContext(nfProj.messages, nfProj, [u1, a1, nonFork])).toBe(nfProj.messages);
  });
});

describe("formatEntryForRead", () => {
  it("renders thinking optionally and formats custom and bash entries", () => {
    const a = msgEntry(
      "a1",
      makeAssistant([
        { type: "thinking", thinking: "secret" },
        { type: "text", text: "answer" },
        { type: "toolCall", id: "t1", name: "read", arguments: { path: "f" } },
      ]),
    );
    expect(formatEntryForRead(a, true)).toContain("<thinking>\nsecret\n</thinking>");
    expect(formatEntryForRead(a, false)).not.toContain("secret");
    expect(formatEntryForRead(a, false)).toContain('read({"path":"f"})');

    const bash = msgEntry("b1", {
      role: "bashExecution",
      command: "ls",
      output: "a.txt",
      exitCode: 0,
      cancelled: false,
      truncated: false,
      timestamp: 1_000,
    });
    expect(formatEntryForRead(bash)).toBe("$ ls\na.txt");
  });
});
