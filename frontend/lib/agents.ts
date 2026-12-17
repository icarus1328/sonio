import { words } from "./format";

/** The names that the backend gives its agents, in roles.py. A test there compares the two. */
const AGENTS: Record<string, string> = {
  requirements_writer: "Socrates (Requirements Writer)",
  product_analyst: "Aristotle (Product Analyst)",
  software_architect: "Plato (Software Architect)",
  project_manager: "Confucius (Project Manager)",
  setup_engineer: "Archimedes (Setup Engineer)",
  main_engineer: "Hypatia (Main Engineer)",
  backend_engineer: "Leibniz (Backend Engineer)",
  database_engineer: "Diderot (Database Engineer)",
  integration_engineer: "Spinoza (Integration Engineer)",
  qa_engineer: "Popper (QA Engineer)",
  debugging_engineer: "Descartes (Debugging Engineer)",
  user_tester: "William James (User Tester)",
  code_reviewer: "Kant (Code Reviewer)",
};
export const agentName = (role: string) => AGENTS[role] ?? words(role);
