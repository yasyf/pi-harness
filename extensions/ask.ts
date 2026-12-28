import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

interface AskInput {
  question: string;
  options?: string[];
}

const AskParams = {
  type: "object",
  properties: {
    question: { type: "string", description: "The question to ask the user" },
    options: {
      type: "array",
      items: { type: "string", minLength: 1 },
      description: "Choices for the user; omit for free-text input",
    },
  },
  required: ["question"],
  additionalProperties: false,
};

export default function askExtension(pi: ExtensionAPI): void {
  const session = new AbortController();
  pi.on("session_shutdown", () => {
    session.abort();
  });

  pi.registerTool({
    name: "ask",
    label: "Ask",
    description:
      "Ask once for a decision the repo cannot settle; non-blocking, answer arrives as follow-up.",
    promptSnippet: "Ask once for a real decision you cannot settle from the repo (non-blocking)",
    promptGuidelines: [
      "Only ask for a real decision you cannot settle from the repo; otherwise keep working.",
      "Combine related unknowns into one ask call; never ask follow-up or clarifying chains.",
      "After calling ask, continue independent work or end your turn to wait for the answer.",
    ],
    parameters: AskParams,
    async execute(_toolCallId, rawParams, _signal, _onUpdate, ctx) {
      const { question, options } = rawParams as AskInput;
      if (!ctx.hasUI) {
        return {
          content: [{ type: "text", text: "Error: UI not available" }],
          details: { question, status: "unavailable" },
        };
      }
      const { signal } = session;
      const pending = options?.length
        ? ctx.ui.select(question, options, { signal })
        : ctx.ui.input(question, undefined, { signal });
      void pending.then((answer) => {
        if (signal.aborted) return;
        const value = answer?.trim();
        const answered = Boolean(value);
        pi.sendMessage(
          {
            customType: "ask-answer",
            content: answered
              ? `Answer to "${question}": ${value}`
              : `Question dismissed: "${question}"`,
            display: true,
            details: { question, answer: answered ? value : null },
          },
          { deliverAs: "followUp", triggerTurn: true },
        );
      });
      return {
        content: [{ type: "text", text: "asked" }],
        details: { question, options: options ?? null, status: "asked" },
      };
    },
  });
}
