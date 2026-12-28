import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));

function collectSources(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "tests" || entry.name === "node_modules") continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...collectSources(full));
    else if (entry.name.endsWith(".ts") && !entry.name.endsWith(".test.ts")) out.push(full);
  }
  return out;
}

describe("compaction LOC budget", () => {
  it("stays within its formatted line cap and column width", () => {
    const files = collectSources(ROOT);
    const lines = files.flatMap((file) => readFileSync(file, "utf8").split(/\r?\n/));
    const count = files.reduce(
      (sum, file) => sum + readFileSync(file, "utf8").trimEnd().split(/\r?\n/).length,
      0,
    );
    expect(count).toBeLessThanOrEqual(675);
    expect(Math.max(0, ...lines.map((line) => line.length))).toBeLessThanOrEqual(100);
  });
});
