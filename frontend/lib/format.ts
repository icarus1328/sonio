import type { Task, WorkflowSummary } from "./types";

export type Tone = "good" | "warn" | "bad" | "live" | "idle";

const TONES: Record<string, Tone> = {
  VERIFIED: "good", COMPLETED: "good", FINISHED: "good", passed: "good", approved: "good", resolved: "good",
  PARTIALLY_VERIFIED: "warn", AWAITING_APPROVAL: "warn", PAUSED: "warn", BLOCKED: "warn", INTERRUPTED: "warn",
  RETRYING: "warn", REVIEW_REQUIRED: "warn", medium: "warn", pending: "warn",
  FAILED: "bad", failed: "bad", denied: "bad", critical: "bad", high: "bad", rejected: "bad",
  RUNNING: "live", IN_PROGRESS: "live", ASSIGNED: "live",
};
export const tone = (status: string): Tone => TONES[status] ?? "idle";

/** AWAITING_APPROVAL -> Awaiting approval */
export function words(value: string): string {
  const text = value.replaceAll("_", " ").toLowerCase().replace(/^qa\b/, "QA");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Join lines that were only wrapped for the source code. Lists and paragraphs stay. */
export const unwrap = (text: string) => text.replace(/\n(?!\n|[-\d])(?<!\n\n)\s*/g, " ").trim();

const PURPOSES: Record<string, string> = {
  build: "Compile", "tests:agent": "Tests, run by the agent", "tests:task": "Tests, to verify the task",
  "tests:baseline": "Tests, before the work", "tests:final": "Tests, final verification",
  start: "Start the program", trial: "Use the program", "tests:trial_fix": "Tests, after trial fixes",
  "tests:review_fix": "Tests, after review fixes",
};
export const purpose = (value: string) => PURPOSES[value] ?? words(value.replace(":", " "));

export function duration(ms: number | null): string {
  if (ms === null) return "";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 59_950) return `${(ms / 1000).toFixed(1)} s`;
  const seconds = Math.round(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
export const day = (iso: string) =>
  new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export const gb = (mb: number) => `${(mb / 1024).toFixed(1)} GB`;

export function elapsed(workflow: WorkflowSummary, now: number): string {
  if (!workflow.started_at) return "";
  const end = workflow.finished_at ? Date.parse(workflow.finished_at) : now;
  return duration(Math.max(0, end - Date.parse(workflow.started_at)));
}

/** The phases of a workflow and which graph stages belong to each. */
export const PHASES = [
  { name: "Specify", stages: ["prepare", "requirements"] },
  { name: "Design", stages: ["architecture", "environment", "plan", "approve_plan"] },
  { name: "Build", stages: ["dispatch", "implement", "verify", "repair", "team"] },
  { name: "Review", stages: ["review", "address_review", "trial", "fix_trial"] },
  { name: "Verify", stages: ["final_verify", "report"] },
];
export const STAGE_TEXT: Record<string, string> = {
  queued: "Waiting to start", prepare: "Preparing the workspace", requirements: "Analysing requirements",
  architecture: "Designing the architecture", environment: "Setting up the environment", plan: "Planning the work",
  approve_plan: "Checking plan approval", dispatch: "Choosing the next task", implement: "Implementing",
  verify: "Verifying a task", repair: "Repairing a failure", team: "Several agents work at the same time", review: "Reviewing the change",
  address_review: "Addressing review findings", trial: "Trying out the program", fix_trial: "Fixing what did not work", final_verify: "Final verification", report: "Writing the report",
};

export function phaseIndex(workflow: Pick<WorkflowSummary, "stage" | "status">): number {
  if (workflow.status === "COMPLETED") return PHASES.length;
  return PHASES.findIndex((p) => p.stages.includes(workflow.stage));
}

/** Tasks on the longest dependency chain: the ones that determine the earliest possible finish. */
export function criticalPath(tasks: Task[]): Set<string> {
  const best = new Map<string, string[]>();
  for (const task of [...tasks].sort((a, b) => a.number - b.number)) {
    const longest = task.depends_on
      .map((id) => best.get(id) ?? [])
      .reduce<string[]>((a, b) => (b.length > a.length ? b : a), []);
    best.set(task.id, [...longest, task.id]);
  }
  return new Set([...best.values()].reduce<string[]>((a, b) => (b.length > a.length ? b : a), []));
}
