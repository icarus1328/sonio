"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { AgentDefinition, Model, ProjectDetail } from "@/lib/types";
import { ErrorNote } from "./ui";

interface ModelList { models: Model[] }

/** What the developer sets for one project: its budget, and which model each agent uses here. */
export function ProjectSettings({ project, onDone }: { project: ProjectDetail; onDone: () => void }) {
  const settings = project.settings;
  const [money, setMoney] = useState(settings.budget_usd ? String(settings.budget_usd) : "");
  const [minutes, setMinutes] = useState(settings.budget_minutes ? String(settings.budget_minutes) : "");
  const [local, setLocal] = useState(Boolean(settings.local_only));
  const [chosen, setChosen] = useState<Record<string, string>>(settings.agent_models ?? {});
  const models = useApi<ModelList>("/models");
  const agents = useApi<AgentDefinition[]>("/agents");
  const { busy, error, run } = useAction(onDone);
  const usable = (models.data?.models ?? []).filter((m) => m.installed && m.supports_tools && !(local && m.cloud));
  const working = (agents.data ?? []).filter((a) => a.role !== "requirements_writer");
  const choice = (role: string, label: string, same: string) => (
    <label className="field" key={role}>
      <span>{label}</span>
      <select value={chosen[role] ?? ""} onChange={(e) => setChosen({ ...chosen, [role]: e.target.value })}>
        <option value="">{same}</option>
        {usable.map((m) => (
          <option key={m.id} value={m.id}>{m.cloud ? `${m.model_ref} (${m.cloud})` : `${m.model_ref} (this computer)`}</option>
        ))}
      </select>
    </label>
  );
  return (
    <details>
      <summary>Budget and models of this project</summary>
      <form
        className="panel stack"
        style={{ marginTop: 12 }}
        onSubmit={(e) => {
          e.preventDefault();
          const kept = Object.fromEntries(Object.entries(chosen).filter(([, id]) => id && usable.some((m) => m.id === id)));
          void run(() =>
            api(`/projects/${project.id}/settings`, "PATCH", {
              budget_usd: Number(money) || 0,
              budget_minutes: Number(minutes) || 0,
              local_only: local,
              agent_models: kept,
            }),
          );
        }}
      >
        <div className="row" style={{ alignItems: "end" }}>
          <label className="field">
            <span>Most to spend on one piece of work, in US dollars</span>
            <input type="number" min={0} step={0.5} value={money} placeholder="No limit" onChange={(e) => setMoney(e.target.value)} />
          </label>
          <label className="field">
            <span>Longest time for one piece of work, in minutes</span>
            <input type="number" min={0} step={5} value={minutes} placeholder="No limit" onChange={(e) => setMinutes(e.target.value)} />
          </label>
        </div>
        <p className="muted small">
          When a limit is reached, the work pauses before the next call of a model and every agent keeps its place. Raise the limit here and choose Resume.
        </p>
        <label className="row small">
          <input type="checkbox" checked={local} onChange={(e) => setLocal(e.target.checked)} />
          <span>
            Only models on this computer. <span className="muted">Nothing of this project is sent to a cloud model. Work pauses if an agent has no local model.</span>
          </span>
        </label>
        <div className="models-grid">
          {choice("default", "All agents of this project", "As set in Neural Core")}
          {working.map((a) => choice(a.role, a.title, "Same as all agents"))}
        </div>
        <p className="muted small">A change counts from the next piece of work that an agent starts. Work that is paused goes on with the new model.</p>
        <div className="row spread">
          <span />
          <button className="button primary" disabled={busy}>Save</button>
        </div>
        <ErrorNote>{error ?? models.error ?? agents.error}</ErrorNote>
      </form>
    </details>
  );
}
