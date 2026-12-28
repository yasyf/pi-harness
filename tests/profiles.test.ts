import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "vitest";
import { fileURLToPath } from "node:url";

const PROFILES_DIR = join(dirname(fileURLToPath(import.meta.url)), "..", "profiles");
const OWN_REPO = "git:github.com/yasyf/pi-harness";
const CAPTAIN_HOOK_REMOTE =
  "git:github.com/yasyf/captain-hook@7333fd9867def5d2e802de341a489ffd8dd5304a";

test("every profile pins each package source to a sha, tag or version", () => {
  for (const name of readdirSync(PROFILES_DIR)) {
    const file = join(PROFILES_DIR, name, "settings.json");
    const { packages } = JSON.parse(readFileSync(file, "utf8"));
    for (const pkg of packages) {
      const source: string = typeof pkg === "string" ? pkg : pkg.source;
      if (source === OWN_REPO) continue;
      assert.match(source, /^(git:.+@[\w.-]+|npm:.+@\d[\w.-]*)$/, `${name}: ${source} is unpinned`);
    }
  }
});

test("remote and orchestrator do no paid idle work", () => {
  for (const name of ["remote", "orchestrator"]) {
    const settings = JSON.parse(readFileSync(join(PROFILES_DIR, name, "settings.json"), "utf8"));
    assert.equal(settings.cacheWarming, "off", name);
    assert.equal(settings.defaultProjectTrust, "never", name);
    assert.equal(settings.quietStartup, true, name);
  }
});

test("local never warms the cache while idle", () => {
  const file = join(PROFILES_DIR, "local", "settings.json");
  assert.notEqual(JSON.parse(readFileSync(file, "utf8")).cacheWarming, "idle");
});

test("remote selects captain-hook once without excluding extensions", () => {
  const file = join(PROFILES_DIR, "remote", "settings.json");
  const { packages } = JSON.parse(readFileSync(file, "utf8"));
  const entries = packages.filter((pkg: string | { source: string; extensions?: unknown }) => {
    const source = typeof pkg === "string" ? pkg : pkg.source;
    return /^git:github\.com\/yasyf\/captain-hook(?:@|$)/.test(source);
  });
  assert.equal(entries.length, 1);
  const [entry] = entries;
  assert.equal(typeof entry === "string" ? entry : entry.source, CAPTAIN_HOOK_REMOTE);
  if (typeof entry !== "string") assert.equal(entry.extensions, undefined);
});
