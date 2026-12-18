"use client";

import { OwnAgent } from "@/components/OwnAgent";
import { ErrorNote } from "@/components/ui";
import { api } from "@/lib/api";
import { unwrap, words } from "@/lib/format";
import { useAction, useApi } from "@/lib/hooks";
import type { AgentDefinition, ModelList } from "@/lib/types";

export default function AgentsPage() {
  const agents = useApi<AgentDefinition[]>("/agents");
  const models = useApi<ModelList>("/models");
  const { busy, error, run } = useAction(models.reload);
  const usable = models.data?.models.filter((m) => m.installed && m.supports_tools) ?? [];
  const chosen = new Map(models.data?.assignments.map((a) => [a.role, a.model_id]));
  return (
    <div className="stack wide">
      <div className="stack">
        <h1>Taskforce</h1>
        <p className="muted prose">The agents that build your software. Each role has its own instructions, tools and write permissions. Copy those that write code or tests to get more of them, each with wishes of its own, and give them tasks in the Plan tab of a project.</p>
      </div>
      <ErrorNote>{agents.error ?? error}</ErrorNote>
      <ul className="list">
        {agents.data?.map((a) => (
          <li key={a.id} className="stack">
            <div className="row spread">
              <div>
                <h2>{a.title}</h2>
                <p className="muted">{a.description}</p>
                {a.extra && <p className="prose small">{a.extra}</p>}
                {(a.copyable || a.base_role) && <OwnAgent agent={a} onDone={agents.reload} />}
              </div>
              <label className="row small">
                <span className="muted">Model</span>
                <select
                  className="inline"
                  aria-label={`Model for ${a.title}`}
                  disabled={busy || !models.data}
                  value={chosen.get(a.role) ?? ""}
                  onChange={(e) => run(() => api(`/models/roles/${a.role}`, "PUT", { model_id: e.target.value || null }))}
                >
                  <option value="">Use the default</option>
                  {usable.map((m) => <option key={m.id} value={m.id}>{m.model_ref}{m.cloud && ` (${m.cloud})`}</option>)}
                </select>
              </label>
            </div>
            <details className="small">
              <summary>Permissions and instructions, version {a.version}</summary>
              <div className="stack" style={{ paddingTop: 10 }}>
                <p>
                  <span className="muted">Tools: </span>
                  {a.tools.length ? <code>{a.tools.join(", ")}</code> : "none, returns structured output only"}
                </p>
                <p>
                  <span className="muted">May write: </span>
                  {a.write_globs.length ? <>files owned by its task, and <code>{a.write_globs.join(", ")}</code></> : "nothing"}
                </p>
                <p className="prose">{unwrap(a.instructions)}</p>
                {a.guides.map((g) => (
                  <div key={g.activity} className="panel stack">
                    <h3>{`${words(g.activity)}: ${g.skill}`}</h3>
                    <p className="muted">
                      Added for this activity when the model has skills turned on. Adapted from Superpowers.
                    </p>
                    <p className="prose">{unwrap(g.text)}</p>
                  </div>
                ))}
              </div>
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}
