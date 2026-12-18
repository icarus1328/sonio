"use client";

import { useEffect, useRef } from "react";
import { runName } from "@/lib/agents";
import { useApi } from "@/lib/hooks";

export interface LiveAgent {
  run_id: string; role: string; title: string | null; purpose: string; task_id: string | null;
  model_ref: string | null; model_calls: number;
  todo: { text: string; state: "pending" | "in_progress" | "done" }[];
  calls: { tool: string; shown: string; ok: boolean }[];
  writing: boolean; text: string; thinking: string; calling: string | null; doing: string | null;
}

const MARK = { done: "✓", in_progress: "▸", pending: "○" } as const;
const STATE = { done: "Done", in_progress: "Being done", pending: "To do" } as const;

function now(agent: LiveAgent): string {
  if (agent.doing) return `Running ${agent.doing}`;
  if (agent.writing && agent.calling) return `Writing a call of ${agent.calling}`;
  if (agent.writing) return agent.text ? "Writing" : "Thinking";
  return "Waiting for its model";
}

/** The end of a text that grows, kept in view. */
function Tail({ text, label }: { text: string; label: string }) {
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [text]);
  return <pre ref={box} className="output live-text" aria-label={label}>{text}</pre>;
}

export function LiveAgentCard({ agent }: { agent: LiveAgent }) {
  const left = agent.todo.filter((t) => t.state !== "done").length;
  return (
    <li className="panel stack live-agent">
      <div className="row spread">
        <span>
          <strong>{runName(agent)}</strong> <span className="muted">{agent.purpose}</span>
        </span>
        <span className="muted small num">{[agent.model_ref, `${agent.model_calls} model calls`].filter(Boolean).join(", ")}</span>
      </div>
      <p className="small" role="status">{now(agent)}</p>
      {agent.todo.length > 0 && (
        <div>
          <h4 className="small muted">{`Its todo list, ${left} still to do`}</h4>
          <ul className="todo small">
            {agent.todo.map((t, n) => (
              <li key={n} data-state={t.state}>
                <span aria-hidden="true">{MARK[t.state]}</span> <span className="sr-only">{`${STATE[t.state]}: `}</span>{t.text}
              </li>
            ))}
          </ul>
        </div>
      )}
      {agent.calls.length > 0 && (
        <div>
          <h4 className="small muted">Its last tool calls</h4>
          <ol className="small calls">
            {agent.calls.map((c, n) => (
              <li key={n}>
                <code>{c.tool}</code> {c.shown && <code className="muted">{c.shown}</code>}{" "}
                {!c.ok && <span className="status" data-tone="bad">Not accepted</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
      {agent.thinking && (
        <details className="small">
          <summary>Its reasoning</summary>
          <Tail text={agent.thinking} label="Reasoning of the model" />
        </details>
      )}
      {agent.text && <Tail text={agent.text} label="What the model is writing" />}
    </li>
  );
}

/** Every agent that is at work on this piece of work, as it works. Asked for once a second while the work runs. */
export function Live({ workflowId }: { workflowId: string }) {
  const { data } = useApi<LiveAgent[]>(`/workflows/${workflowId}/live`, 0, 1000);
  if (!data || data.length === 0) return null;
  return (
    <section className="stack" aria-label="At work now">
      <h2>{data.length === 1 ? "At work now: 1 agent" : `At work now: ${data.length} agents`}</h2>
      <ul className="list live">
        {data.map((agent) => <LiveAgentCard key={agent.run_id} agent={agent} />)}
      </ul>
    </section>
  );
}
