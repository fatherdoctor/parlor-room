// What the working line says about the present step. The words come from the closed table below and a number, never
// from a step: a command, a path, a query or the name of an unknown tool can hold a password, and the line stands on
// the screen all the time.
import { isToolResult, isToolStep } from "./transcript-view.js";

const counted = (verb, noun) => count => count === 1 ? `${verb} a ${noun}` : `${verb} ${count} ${noun}s`;

const TOOLS = [
  { names: ["Read", "NotebookRead"], words: counted("Reads", "file"), files: true },
  { names: ["Edit", "Write", "MultiEdit", "NotebookEdit", "File change"], words: counted("Changes", "file"), files: true },
  { names: ["Bash", "PowerShell", "Command"], words: counted("Runs", "command") },
  { names: ["Grep", "Glob", "LS"], words: () => "Searches the files" },
  { names: ["WebSearch", "WebFetch", "Web search"], words: () => "Looks on the web" },
  { names: ["Task", "Agent"], words: () => "Works with a helper" },
  { names: ["TodoWrite"], words: () => "Plans the work" },
];
const MESSAGE = { words: () => "Writes to another session" };
const OTHER = { words: () => "Uses a tool" };

// A result belongs to the step before it, so it is no step of its own.
export function isAgentStep(item) {
  return item.kind === "peer" ? item.direction === "sent" : isToolStep(item) && !isToolResult(item);
}

function kindOf(step) {
  if (step.kind === "peer") return MESSAGE;
  // Codex puts the failure before the name.
  const name = String(step.summary || step.text).replace(/^Tool (?:failed|declined): /, "");
  return TOOLS.find(tool => tool.names.includes(name)) ?? OTHER;
}

// The file of a step, or the step itself when its text does not say one: then each step counts.
function fileOf(step) {
  try {
    const path = JSON.parse(step.text)?.file_path;
    return typeof path === "string" ? path : step;
  } catch {
    return step;
  }
}

export function activityWords(events) {
  const steps = [];
  let kind = null;
  for (let index = events.length - 1; index >= 0; index--) {
    const item = events[index];
    // A message of the person starts the turn; one of the agent ends the steps before it.
    if (item.kind !== "peer" && (item.role === "user" || item.role === "assistant")) break;
    if (!isAgentStep(item)) continue;
    const found = kindOf(item);
    if (kind && found !== kind) break;
    kind = found;
    steps.push(item);
  }
  if (!kind) return "Working";
  return kind.words(kind.files ? new Set(steps.map(fileOf)).size : steps.length);
}
