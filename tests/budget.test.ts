import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { test } from "vitest";
import { fileURLToPath } from "node:url";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const EXTENSIONS_DIR = join(REPO_ROOT, "extensions");
const MAX_ASK_LINES = 74;
const MAX_LIVING_ARTIFACTS_SKILL_LINES = 62;
const MAX_LIVING_ARTIFACTS_TEST_LINES = 255;
const MAX_COLUMNS = 100;

function listSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listSourceFiles(full));
    else if (entry.name.endsWith(".ts")) out.push(full);
  }
  return out;
}

function lineCount(text: string): number {
  return text.length === 0 ? 0 : text.replace(/\r?\n$/, "").split(/\r?\n/).length;
}

function assertBudget(relPath: string, maxLines: number): void {
  const text = readFileSync(join(REPO_ROOT, relPath), "utf8");
  const count = lineCount(text);
  assert.ok(count <= maxLines, `${relPath} has ${count} lines; cap is ${maxLines}`);
  const longLines = text
    .split(/\r?\n/)
    .map((line, i) => ({ line: i + 1, width: line.length }))
    .filter(({ width }) => width > MAX_COLUMNS);
  assert.deepEqual(longLines, [], `${relPath} exceeds ${MAX_COLUMNS} columns`);
}

test("ask extension stays within its line budget and column width", () => {
  assertBudget("extensions/ask.ts", MAX_ASK_LINES);
});

test("living-artifacts skill and test stay within their line budgets and column width", () => {
  assertBudget("skills/living-artifacts/SKILL.md", MAX_LIVING_ARTIFACTS_SKILL_LINES);
  assertBudget("tests/living-artifacts.test.ts", MAX_LIVING_ARTIFACTS_TEST_LINES);
});

test("nothing sleeps or polls", () => {
  const offenders = listSourceFiles(EXTENSIONS_DIR)
    .filter((file) => /\b(?:sleep|setInterval)\(/.test(readFileSync(file, "utf8")))
    .map((file) => basename(file));
  assert.deepEqual(offenders, []);
});
