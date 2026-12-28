import type { AgentMessage } from "@earendil-works/pi-agent-core";
import type {
  Api,
  AssistantMessage,
  Model,
  ToolResultMessage,
  Usage,
  UserMessage,
} from "@earendil-works/pi-ai";
import type {
  ProjectedSessionEntry,
  SessionEntry,
  SessionMessageEntry,
  SessionProjection,
} from "@earendil-works/pi-coding-agent";

export function makeModel(overrides: Partial<Model<Api>> = {}): Model<Api> {
  return {
    id: "test-model",
    name: "Test Model",
    api: "anthropic-messages",
    provider: "anthropic",
    baseUrl: "https://example.invalid",
    input: ["text"],
    reasoning: true,
    contextWindow: 200_000,
    maxTokens: 8_192,
    promptCache: { short: 300, long: 3_600 },
    cost: { input: 3, output: 15, cacheRead: 0.3, cacheWrite: 3.75 },
    ...overrides,
  };
}

export function makeUsage(overrides: Partial<Usage> = {}): Usage {
  const input = overrides.input ?? 100;
  const output = overrides.output ?? 50;
  const cacheRead = overrides.cacheRead ?? 1_000;
  const cacheWrite = overrides.cacheWrite ?? 200;
  const cost = overrides.cost ?? {
    input: 0.01,
    output: 0.02,
    cacheRead: 0.005,
    cacheWrite: 0.01,
    total: 0.045,
  };
  return {
    input,
    output,
    cacheRead,
    cacheWrite,
    totalTokens: overrides.totalTokens ?? input + output + cacheRead + cacheWrite,
    ...overrides,
    cost,
  };
}

export function makeUser(text: string, timestamp = 1_000): UserMessage {
  return { role: "user", content: [{ type: "text", text }], timestamp };
}

export function makeAssistant(
  content: AssistantMessage["content"],
  overrides: Partial<AssistantMessage> = {},
): AssistantMessage {
  return {
    role: "assistant",
    content,
    api: "anthropic-messages",
    provider: "anthropic",
    model: "test-model",
    usage: makeUsage(),
    stopReason: "stop",
    timestamp: 2_000,
    ...overrides,
  };
}

export function makeToolResult(
  toolCallId: string,
  text: string,
  overrides: Partial<ToolResultMessage> = {},
): ToolResultMessage {
  return {
    role: "toolResult",
    toolCallId,
    toolName: "read",
    content: [{ type: "text", text }],
    isError: false,
    timestamp: 3_000,
    ...overrides,
  };
}

export function msgEntry(
  id: string,
  message: AgentMessage,
  parentId: string | null = null,
): SessionMessageEntry {
  return {
    type: "message",
    id,
    parentId,
    timestamp: new Date(1_000).toISOString(),
    message,
  };
}

export function projected(
  sourceEntry: SessionEntry,
  messages: AgentMessage[],
): ProjectedSessionEntry {
  return { sourceEntry, messages };
}

export function makeProjection(entries: ProjectedSessionEntry[]): SessionProjection {
  return {
    entries,
    messages: entries.flatMap((e) => e.messages),
    thinkingLevel: "medium",
    model: { provider: "anthropic", modelId: "test-model" },
  };
}
