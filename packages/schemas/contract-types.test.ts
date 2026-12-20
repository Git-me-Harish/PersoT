import type { Decision, Event as AgentEvent, TaskSpec } from "./generated/contracts";

export const task: TaskSpec = {
  goal: "Check seat availability",
  origin: "chat",
  acceptance_criteria: ["Return the available seat IDs"],
};

export const ask: Decision = { kind: "ask_user", question: "Which date?" };

export function describe(event: AgentEvent): string {
  switch (event.schema) {
    case "orbit.agent.action/v1":
      return event.intent_text;
    case "orbit.agent.state/v1":
      return event.state;
    default:
      return event satisfies never;
  }
}

// @ts-expect-error A free-form command is not an agent decision.
const unknownDecision: Decision = { kind: "execute" };
// @ts-expect-error Each task requires at least one acceptance criterion.
const incomplete: TaskSpec = { goal: "Search", origin: "chat", acceptance_criteria: [] };
