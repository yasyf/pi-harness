import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  contentText,
  fauxAssistantMessage,
  fauxProvider,
  fauxToolCall,
  getSystemMessageText,
  InMemoryCredentialStore,
  type Message,
  type ToolCall,
} from "@earendil-works/pi-ai";
import {
  createAgentSession,
  DefaultResourceLoader,
  defineTool,
  ModelRuntime,
  SessionManager,
  SettingsManager,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { test } from "vitest";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const TAILNET_URL = "https://box.tailnet.ts.net:41443/p/deploy-status--a1b2";
const SHOW_CMD = "cc-present show deploy-status.page.json --session sess-1";
const WAKE_CMD = 'ccu task ask-1 "Refresh deploy status" --at 1h';

interface PageDoc {
  title: string;
  glance: { tone: string; status: string };
  blocks: unknown[];
  type?: unknown;
}

interface ShowRecord {
  file: string;
  session: string;
  replace: boolean;
  url: string;
  doc: PageDoc;
}

function lastToolText(messages: Message[]): string {
  const msg = messages[messages.length - 1];
  if (msg.role !== "toolResult") throw new Error(`expected toolResult, got ${msg.role}`);
  return contentText(msg.content);
}

function extractSkillLocation(systemText: string, skillName: string): string {
  const re = new RegExp(`<name>${skillName}</name>[\\s\\S]*?<location>([^<]+)</location>`);
  const match = systemText.match(re);
  assert.ok(match, `missing ${skillName} skill in system prompt`);
  return match[1];
}

function makePage(title: string, status: string, percent: number): PageDoc {
  return {
    title,
    glance: { tone: "info", status },
    blocks: [{ kind: "stat", label: "Canary traffic", value: `${percent}%` }],
  };
}

function bashCall(command: string): ToolCall {
  return fauxToolCall("bash", { command });
}

function toolTurn(...calls: ToolCall[]) {
  return fauxAssistantMessage(calls, { stopReason: "toolUse" });
}

test("living-artifacts skill drives tailnet page, single wake, and change-only pings", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pi-living-artifacts-"));
  const commands: string[] = [];
  const shows: ShowRecord[] = [];
  const wakes: string[] = [];
  const pings: string[] = [];
  let urlSeq = 0;
  let activeUrl: string | undefined;

  const stubBash = defineTool({
    name: "bash",
    label: "Bash",
    description: "Run shell commands",
    parameters: Type.Object({ command: Type.String() }),
    async execute(_id, { command }) {
      commands.push(command);
      const showMatch = command.match(/^cc-present show (\S+) --session (\S+)(\s+--replace)?$/);
      if (showMatch) {
        const [, file, sessionId, replaceFlag] = showMatch;
        const replace = Boolean(replaceFlag);
        const doc = JSON.parse(readFileSync(join(dir, file), "utf8")) as PageDoc;
        if (!activeUrl || replace) {
          urlSeq++;
          activeUrl = urlSeq === 1 ? TAILNET_URL : `${TAILNET_URL}-${urlSeq}`;
        }
        shows.push({ file, session: sessionId, replace, url: activeUrl, doc });
        const lines = [
          `session: ${sessionId}`,
          "url: http://127.0.0.1:41440/p/deploy-status--a1b2",
          `tailnet: ${activeUrl}`,
          "channel: inactive",
        ];
        return { content: [{ type: "text", text: lines.join("\n") }], details: {} };
      }
      if (/^ccu task \S+ .+ --at \S+$/.test(command)) {
        wakes.push(command);
        return { content: [{ type: "text", text: "queued wake" }], details: {} };
      }
      if (command.startsWith("cc-slack dm-status ")) {
        pings.push(command);
        return { content: [{ type: "text", text: "posted" }], details: {} };
      }
      throw new Error(`unexpected command: ${command}`);
    },
  });

  const settingsManager = SettingsManager.inMemory({ cacheWarming: "off" });
  const loader = new DefaultResourceLoader({
    cwd: dir,
    agentDir: dir,
    settingsManager,
    noExtensions: true,
    noSkills: true,
    noPromptTemplates: true,
    noThemes: true,
    noContextFiles: true,
    additionalSkillPaths: [join(REPO_ROOT, "skills")],
  });
  await loader.reload();

  const { skills, diagnostics } = loader.getSkills();
  assert.deepEqual(diagnostics, []);
  const skillNames = skills.map((skill) => skill.name);
  assert.deepEqual(skillNames, ["living-artifacts"]);

  const modelRuntime = await ModelRuntime.create({
    credentials: new InMemoryCredentialStore(),
    modelsPath: null,
    refreshOnCreate: false,
  });
  const faux = fauxProvider();
  modelRuntime.registerNativeProvider(faux.provider);
  await modelRuntime.setRuntimeApiKey(faux.provider.id, "test");

  const { session } = await createAgentSession({
    cwd: dir,
    agentDir: dir,
    modelRuntime,
    model: faux.getModel(),
    thinkingLevel: "off",
    tools: ["read", "write", "bash"],
    customTools: [stubBash],
    resourceLoader: loader,
    sessionManager: SessionManager.inMemory(dir),
    settingsManager,
  });

  try {
    let publishedUrl = "";
    faux.setResponses([
      (context) => {
        const first = context.messages[0];
        if (first.role !== "system") throw new Error(`expected system, got ${first.role}`);
        const location = extractSkillLocation(getSystemMessageText(first), "living-artifacts");
        return toolTurn(fauxToolCall("read", { path: location }));
      },
      (context) => {
        const skillText = lastToolText(context.messages);
        for (const phrase of [
          "cc-present show",
          "cc-present update-block",
          "cc-present push",
          "ccu task",
          "--at",
          "tailnet:",
          "never create a cron job",
        ]) {
          assert.ok(skillText.includes(phrase), `skill missing ${phrase}`);
        }
        const page = makePage("Deploy status: canary at 10%", "Canary healthy at 10%", 10);
        const args = { path: "deploy-status.page.json", content: JSON.stringify(page) };
        return toolTurn(fauxToolCall("write", args));
      },
      () => toolTurn(bashCall(SHOW_CMD)),
      (context) => {
        const match = lastToolText(context.messages).match(/^tailnet:\s+(\S+)$/m);
        assert.ok(match, "cc-present show did not return a tailnet URL");
        publishedUrl = match[1];
        const pingCmd = `cc-slack dm-status "Deploy status live: ${publishedUrl}"`;
        return toolTurn(bashCall(WAKE_CMD), bashCall(pingCmd));
      },
      () => fauxAssistantMessage(`Live deploy status page: ${publishedUrl}`),
    ]);

    await session.prompt("update me hourly on deploy status");

    assert.equal(session.isStreaming, false);
    assert.equal(shows.length, 1);
    assert.equal(shows[0].replace, false);
    assert.equal(shows[0].url, TAILNET_URL);
    assert.equal(shows[0].doc.title, "Deploy status: canary at 10%");
    assert.equal(shows[0].doc.type, undefined);
    assert.equal(shows[0].doc.blocks.length, 1);
    assert.equal(wakes.length, 1);
    assert.match(wakes[0], /--at 1h$/);
    assert.equal(pings.length, 1);
    assert.ok(pings[0].includes(TAILNET_URL));
    const usedCronOrSleep = commands.some((cmd) => /\b(cron|crontab|sleep)\b/i.test(cmd));
    assert.equal(usedCronOrSleep, false);

    faux.setResponses([
      () => toolTurn(bashCall(WAKE_CMD)),
      () => fauxAssistantMessage("No change; next check scheduled."),
    ]);

    await session.prompt("Wake: hourly deploy status check; unchanged at 10%.");

    assert.equal(shows.length, 1);
    assert.equal(wakes.length, 2);
    assert.equal(pings.length, 1);

    faux.setResponses([
      () => {
        const page = makePage("Deploy status: canary at 50%", "Canary advanced to 50%", 50);
        const args = { path: "deploy-status.page.json", content: JSON.stringify(page) };
        return toolTurn(fauxToolCall("write", args));
      },
      () => toolTurn(bashCall(SHOW_CMD)),
      () => {
        const pingCmd = `cc-slack dm-status "Canary advanced to 50%: ${publishedUrl}"`;
        return toolTurn(bashCall(WAKE_CMD), bashCall(pingCmd));
      },
      () => fauxAssistantMessage(`Updated in place: ${publishedUrl}`),
    ]);

    await session.prompt("Wake: hourly deploy status check; canary advanced to 50%.");

    assert.equal(shows.length, 2);
    assert.equal(shows[1].replace, false);
    assert.equal(shows[1].url, shows[0].url);
    assert.equal(shows[1].doc.title, "Deploy status: canary at 50%");
    assert.equal(wakes.length, 3);
    assert.equal(pings.length, 2);
    assert.ok(pings[1].includes(TAILNET_URL));
  } finally {
    session.dispose();
    await modelRuntime.dispose();
    rmSync(dir, { recursive: true, force: true });
  }
});
