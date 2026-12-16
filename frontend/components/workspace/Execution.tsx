"use client";

import { useState } from "react";
import { agentName } from "@/lib/agents";
import { clock, duration, purpose, words } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { AgentRun, Command, WorkflowDetail } from "@/lib/types";
import { Empty, ErrorNote, Section, Status } from "../ui";

interface ToolCall {
  id: string; sequence: number; tool: string; arguments: Record<string, unknown>; ok: boolean; result: string;
}

function ToolCalls({ runId, live }: { runId: string; live: boolean }) {
  const { data, error } = useApi<ToolCall[]>(`/agent-runs/${runId}/tool-calls`, 0, live ? 2000 : undefined);
  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!data) return <p className="muted small">Loading</p>;
  if (data.length === 0) return <p className="muted small">This run used no tools. It returned structured output.</p>;
  return (
    <ol className="stack small calls">
      {data.map((t) => (
        <li key={t.id}>
          <details>
            <summary>
              <code>{t.tool}</code> {typeof t.arguments.path === "string" && <code className="muted">{t.arguments.path}</code>}{" "}
              {!t.ok && (
                <span className="status" data-tone="bad">
                  Not accepted
                </span>
              )}
            </summary>
            <pre className="output">{`${JSON.stringify(t.arguments, null, 2)}\n\n${t.result}`}</pre>
          </details>
        </li>
      ))}
    </ol>
  );
}

function RunRow({ run }: { run: AgentRun }) {
  const [open, setOpen] = useState(false);
  const facts = [
    clock(run.created_at), run.model_ref, run.skills.length > 0 && `skill ${run.skills.join(", ")}`, `${run.inference_calls} model calls`,
    `${run.completion_tokens.toLocaleString()} tokens written`, `${duration(run.inference_ms)} inference`,
  ];
  return (
    <li>
      <details className="entry" onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary>
          <span className="head">
            <span>
              <strong>{agentName(run.role)}</strong> <span className="muted">{run.purpose}</span>
            </span>
            <Status value={run.status} />
          </span>
          <span className="muted small num sub">{facts.filter(Boolean).join(", ")}</span>
        </summary>
        <div className="stack body">
          {run.summary && <p className="prose">{run.summary}</p>}
          <ErrorNote>{run.error}</ErrorNote>
          {open && <ToolCalls runId={run.id} live={run.status === "RUNNING"} />}
        </div>
      </details>
    </li>
  );
}

export function Agents({ workflow }: { workflow: WorkflowDetail }) {
  if (workflow.agent_runs.length === 0) return <Empty>No agent has worked on this yet.</Empty>;
  return (
    <Section title="Agent runs, newest first">
      <ul className="list">
        {[...workflow.agent_runs].reverse().map((r) => (
          <RunRow key={r.id} run={r} />
        ))}
      </ul>
    </Section>
  );
}

function commandResult(c: Command): { value: string; label: string } {
  if (c.decision === "denied") return { value: "denied", label: "Denied" };
  if (c.outcome === null) return { value: "RUNNING", label: "Running" };
  if (c.exit_code === null) return { value: "failed", label: words(c.outcome) };
  return { value: c.exit_code === 0 ? "passed" : "failed", label: `Exit ${c.exit_code}` };
}

export function Execution({ workflow }: { workflow: WorkflowDetail }) {
  const [selected, setSelected] = useState<string | null>(null);
  const commands = [...workflow.commands].reverse();
  const current = commands.find((c) => c.id === selected) ?? commands[0];
  const { data, error } = useApi<{ output: string }>(current ? `/commands/${current.id}/output` : null);
  if (!current) return <Empty>No command has run yet.</Empty>;
  return (
    <div className="halves">
      <Section title="Commands">
        <div className="table-wrap tall">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Purpose</th>
                <th>Result</th>
                <th className="right">Duration</th>
              </tr>
            </thead>
            <tbody>
              {commands.map((c) => (
                <tr key={c.id}>
                  <td className="num muted">{clock(c.created_at)}</td>
                  <td>
                    <button className="link" aria-pressed={c.id === current.id} onClick={() => setSelected(c.id)}>
                      {purpose(c.purpose)}
                    </button>
                  </td>
                  <td>
                    <Status {...commandResult(c)} />
                  </td>
                  <td className="right num muted">{duration(c.duration_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>
      <Section
        title={purpose(current.purpose)}
        aside={current.isolation && <span className="muted small">Isolation: {current.isolation}</span>}
      >
        <pre className="output">{current.argv.join(" ")}</pre>
        {current.decision === "denied" && <ErrorNote>{current.decision_reason}</ErrorNote>}
        <ErrorNote>{error}</ErrorNote>
        {data && <pre className="output">{data.output || "(no output)"}</pre>}
      </Section>
    </div>
  );
}
