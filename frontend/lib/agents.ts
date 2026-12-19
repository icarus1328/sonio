import { words } from "./format";

/** The names that the backend gives its agents, in roles.py. A test there compares the two. */
const AGENTS: Record<string, string> = {
  requirements_writer: "Socrates (Requirements Writer)",
  lead: "Marcus Aurelius (Lead)",
  software_architect: "Plato (Software Architect)",
  backend_engineer: "Leibniz (Backend Engineer)",
  frontend_engineer: "Berkeley (Frontend Engineer)",
  database_engineer: "Diderot (Database Engineer)",
  integration_engineer: "Spinoza (Integration Engineer)",
  qa_engineer: "Popper (QA Engineer)",
  debugging_engineer: "Descartes (Debugging Engineer)",
  code_reviewer: "Kant (Code Reviewer)",
  verifier: "Hume (Verifier)",
};

/** Agents that the developer made are only known by the title that comes with the run. */
export const runName = (run: { role: string; title?: string | null }) => AGENTS[run.role] ?? run.title ?? words(run.role);
export const agentName = (role: string) => AGENTS[role] ?? words(role);
