export type WorkflowStatus =
  | "QUEUED" | "RUNNING" | "PAUSED" | "AWAITING_APPROVAL" | "INTERRUPTED" | "COMPLETED" | "FAILED" | "CANCELLED";
export type Verdict = "VERIFIED" | "PARTIALLY_VERIFIED" | "NOT_VERIFIED" | "BLOCKED" | "FAILED";

export interface WorkflowSummary {
  id: string;
  project_id: string;
  request: string;
  status: WorkflowStatus;
  stage: string;
  verdict: Verdict | null;
  control_request: string | null;
  branch: string | null;
  merged_commit: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}
export interface Project {
  id: string;
  name: string;
  objective: string;
  origin: "new" | "imported";
  base_branch: string;
  toolchain: string | null;
  sources: { location: string; folder: string; branch: string; commit: string; languages?: string[]; python?: boolean }[];
  settings: {
    require_plan_approval?: boolean; team?: boolean; parallel?: number; race?: boolean;
    models?: { escalate: boolean; start: string | null; cloud: string | null };
    budget_usd?: number; budget_minutes?: number; // for one piece of work. 0 or nothing: no limit
    agent_models?: Record<string, string>; // role: id of a model. "default" is for agents without their own
    local_only?: boolean;
  };
  created_at: string;
  latest_workflow?: WorkflowSummary | null;
}
export interface GitHubStatus {
  available: boolean; accounts: string[]; account: string | null; signing_in: boolean; error: string | null;
}
export interface GitHubRepository { name: string; url: string; private: boolean }
export interface Decision {
  id: string; number: number; title: string; context: string; decision: string;
  alternatives: string[]; consequences: string; status: string;
}
export interface BuildStage {
  number: number; title: string; criteria: number; workflow_id: string | null;
  status: string | null; verdict: string | null; merged: boolean;
  unconfirmed?: { number: number; statement: string; evidence: string | null }[];
}
export interface ProjectDetail extends Project {
  workspace: string;
  stages: BuildStage[];
  workflows: WorkflowSummary[];
  decisions: Decision[];
}
export interface Requirement { id: string; number: number; kind: string; title: string; description: string }
export interface Criterion {
  id: string; requirement_id: string; number: number; statement: string; status: Verdict; evidence: string | null;
  cited?: { tool: string; input: string; output: string; ok: boolean }[];
}
export interface Task {
  id: string; milestone_id: string | null; number: number; kind: string; title: string; description: string;
  role: string; owned_paths: string[]; state: string; attempts: number; last_error: string | null;
  evidence_id: string | null; depends_on: string[]; crew: CrewMember[];
  race: { name: string; passed: number; total: number; result: string | null; won?: boolean }[] | null;
}
export interface CrewMember { agent: string; model_id: string | null }
export interface Instruction { id: string; task_id: string | null; text: string; done: boolean | null; outcome: string | null }
export interface Lesson {
  id: string; problem: string; cause: string; remedy: string; files: string[]; solved: boolean; times: number; created_at: string;
}
export interface PullRequestPreview {
  possible: boolean; reason: string | null; url: string | null; repository?: string; base?: string; branch?: string;
  account?: string | null; commits?: number; title?: string; body?: string;
}
export interface AgentRun {
  id: string; role: string; title?: string | null; purpose: string; status: string; model_ref: string | null; skills: string[]; summary: string | null;
  error: string | null; inference_calls: number; prompt_tokens: number; completion_tokens: number;
  cache_read_tokens?: number; cache_write_tokens?: number;
  inference_ms: number; created_at: string; finished_at: string | null;
}
export interface Command {
  id: string; purpose: string; argv: string[]; decision: "allowed" | "denied"; decision_reason: string;
  isolation: string | null; exit_code: number | null; outcome: string | null; duration_ms: number | null;
  created_at: string;
}
export interface Check { name: string; status: string; detail: string }
export interface Evidence {
  id: string; task_id: string | null; passed: boolean; summary: string; checks: Check[]; commit_sha: string | null;
}
export interface Finding {
  id: string; source: string; severity: string; path: string | null; line: number | null; message: string;
  status: string; resolution: string | null;
}
export interface Approval {
  id: string; kind: string; title: string; details: { packages?: string[] }; status: string;
}
export interface TestRun {
  id: string; scope: string; total: number; passed: number; failed: number; skipped: number; created_at: string;
}
export interface Spent {
  usd: number; minutes: number; tokens: number; input_tokens: number; cached_tokens: number;
  cache_write_tokens: number; output_tokens: number; unpriced: string[];
}
export interface WorkflowDetail extends WorkflowSummary {
  spent?: Spent;
  architecture: { overview: string; modules: { path: string; purpose: string; public_interface: string[] }[] } | null;
  pull_request: string | null;
  picture: boolean; // whether there is one of the pages
  instructions: Instruction[];
  toolchain: string | null;
  trial: {
    kind?: string; program: string; error: string | null;
    scenarios: { demand: string; status: string; protocol: string | null; reason: string | null }[];
  } | null;
  requirements: Requirement[];
  criteria: Criterion[];
  milestones: { id: string; number: number; title: string }[];
  tasks: Task[];
  agent_runs: AgentRun[];
  commands: Command[];
  test_runs: TestRun[];
  evidence: Evidence[];
  findings: Finding[];
  approvals: Approval[];
  deliverable: { verdict: Verdict; path: string } | null;
}
export interface PlatformEvent {
  id: number; at: string; type: string; message: string; level: string; project_id: string | null;
  workflow_id: string | null; data: Record<string, unknown>;
}
export interface Health { ok: boolean; checks: { name: string; ok: boolean; detail: string }[] }
export interface QueueItem { model: string; label: string; seconds: number }
export interface Resources {
  ram_total_mb: number; ram_available_mb: number; gpus: { name: string; total_mb: number; used_mb: number }[];
  inference: { slots: number; active: QueueItem[]; waiting: QueueItem[] };
}
export interface Model {
  id: string; provider: string; model_ref: string; parameter_size: string | null; quantization: string | null;
  weights_bytes: number | null; max_context: number | null; context_length: number; max_output_tokens: number;
  temperature: number; top_p: number; reasoning_effort: string | null; careful_effort: string | null; gpu_layers: number | null;
  supports_tools: boolean; supports_thinking: boolean; thinking_levels: string[]; use_skills: boolean; installed: boolean;
  cloud: string | null; // the name of the provider, if it does not run on this computer
  // US dollars for a million tokens, as set here. null: the list price
  price_input: number | null; price_output: number | null; price_cache_read: number | null; price_cache_write: number | null;
  edit_format: "replace" | "patch" | null; edits_with: "replace" | "patch";
  list_price: { input: number; output: number; cache_read: number; cache_write: number } | null;
  fit: { placement: string; required_mb: number | null; message: string };
  loaded: { total_bytes: number; gpu_bytes: number; context_length: number | null } | null;
}
export interface LibraryModel {
  name: string; description: string; abilities: string[]; sizes: { label: string; placement: string }[];
  pulls: string; updated: string | null; installed: boolean;
}
export interface Library {
  models: LibraryModel[];
  machine: { gpu: string | null; gpu_mb: number; ram_mb: number; ram_free_mb: number; disk_free: number | null };
  runtime: { ok: boolean; detail: string };
}
export interface LibraryVariant {
  ref: string; bytes: number; context: string; inputs: string; main: boolean; installed: boolean; outdated: boolean;
  fit: { placement: string; message: string };
}
export interface Download { ref: string; total: number; done: number; status: string; detail: string }
export interface CloudProvider {
  id: string; name: string; models: string; key_page: string; needs_url: boolean; url: string;
  connected: boolean; key_hint: string; chosen: number; problem: string | null;
}
export interface CloudModel { ref: string; chosen: boolean; tools: boolean; max_context: number | null }
export interface ModelList {
  models: Model[];
  assignments: { role: string; model_id: string; provisional: boolean; reason: string }[];
  recommendation: { model_id: string; model_ref: string; score: number } | null;
  provider_errors: Record<string, string>;
}
export interface Evaluation {
  id: string; model_id: string; suite_version: string; status: string; score: number | null;
  tokens_per_second: number | null; mean_latency_ms: number | null; peak_gpu_mb: number | null;
  peak_ram_mb: number | null; error: string | null; created_at: string;
  cases: { id: string; category: string; name: string; passed: boolean; detail: string; duration_ms: number }[];
}
export interface RequirementDocument {
  reply: string; title: string; overview: string;
  stories: {
    title: string; priority: string; journey: string;
    scenarios: { given: string; when: string; then: string }[];
  }[];
  edge_cases: string[]; requirements: string[]; entities: { name: string; description: string }[];
  success: string[]; assumptions: string[]; questions: { question: string; options: string[]; assumed: string }[];
}
export interface RequirementChat { id: string; title: string; created_at: string }
export interface RequirementMessage {
  id: string; chat_id: string; role: "user" | "assistant"; status: "RUNNING" | "DONE" | "FAILED" | "CANCELLED";
  stage: string | null; text: string; document: RequirementDocument | null; error: string | null;
  attachments: { id: string; name: string; media_type: string; size: number; note: string | null }[];
}
export interface AgentDefinition {
  id: string; role: string; version: number; title: string; description: string; instructions: string;
  base_role: string | null; extra: string | null; copyable: boolean;
  tools: string[]; write_globs: string[]; guides: { activity: string; skill: string; text: string }[];
}
