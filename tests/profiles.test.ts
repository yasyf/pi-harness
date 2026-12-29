import assert from "node:assert/strict";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { DefaultPackageManager, SettingsManager } from "@earendil-works/pi-coding-agent";
import { test } from "vitest";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const PROFILES_DIR = join(REPO_ROOT, "profiles");
const OWN_REPO = "git:github.com/yasyf/pi-harness";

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

test("remote selects captain-hook once with extensions unfiltered and skills excluded", () => {
  const file = join(PROFILES_DIR, "remote", "settings.json");
  const { packages } = JSON.parse(readFileSync(file, "utf8"));
  const entries = packages.filter((pkg: string | { source: string }) => {
    const source = typeof pkg === "string" ? pkg : pkg.source;
    return /^git:github\.com\/yasyf\/captain-hook(?:@|$)/.test(source);
  });
  assert.equal(entries.length, 1);
  const [entry] = entries;
  assert.equal(typeof entry, "object");
  assert.equal(entry.extensions, undefined);
  assert.deepEqual(entry.skills, []);
});

test("local and orchestrator load living-artifacts while remote excludes skills", async () => {
  const expectedSkill = join(REPO_ROOT, "skills", "living-artifacts", "SKILL.md");
  const dir = mkdtempSync(join(tmpdir(), "pi-profiles-"));
  try {
    for (const [name, expectSkill] of [
      ["local", true],
      ["orchestrator", true],
      ["remote", false],
    ] as const) {
      const file = join(PROFILES_DIR, name, "settings.json");
      const { packages } = JSON.parse(readFileSync(file, "utf8"));
      const entry = packages.find((pkg: string | { source: string }) => {
        const source = typeof pkg === "string" ? pkg : pkg.source;
        return source === OWN_REPO;
      });
      assert.ok(entry, `${name}: missing ${OWN_REPO}`);
      const localEntry = typeof entry === "string" ? REPO_ROOT : { ...entry, source: REPO_ROOT };
      const settingsManager = SettingsManager.inMemory({ packages: [localEntry] });
      const pm = new DefaultPackageManager({ cwd: dir, agentDir: dir, settingsManager });
      const resolved = await pm.resolve();
      const pkgSkills = resolved.skills
        .filter((r) => r.metadata.origin === "package" && r.enabled)
        .map((r) => r.path);
      const pkgExtensions = resolved.extensions.filter(
        (r) => r.metadata.origin === "package" && r.enabled,
      );
      assert.ok(pkgExtensions.length > 0, `${name}: expected pi-harness extensions`);
      assert.deepEqual(pkgSkills, expectSkill ? [expectedSkill] : [], name);
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
