import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { basename, dirname, join } from "node:path";
import { test } from "vitest";
import { fileURLToPath } from "node:url";

const EXTENSIONS_DIR = join(dirname(fileURLToPath(import.meta.url)), "..", "extensions");
const MAX_ASK_LINES = 74;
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

test("ask extension stays within its line budget and column width", () => {
  const text = readFileSync(join(EXTENSIONS_DIR, "ask.ts"), "utf8");
  const count = lineCount(text);
  assert.ok(
    count <= MAX_ASK_LINES,
    `extensions/ask.ts has ${count} lines; cap is ${MAX_ASK_LINES}`,
  );
  const longLines = text
    .split(/\r?\n/)
    .map((line, i) => ({ line: i + 1, width: line.length }))
    .filter(({ width }) => width > MAX_COLUMNS);
  assert.deepEqual(longLines, []);
});

test("nothing sleeps or polls", () => {
  const offenders = listSourceFiles(EXTENSIONS_DIR)
    .filter((file) => /\b(?:sleep|setInterval)\(/.test(readFileSync(file, "utf8")))
    .map((file) => basename(file));
  assert.deepEqual(offenders, []);
});
