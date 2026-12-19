"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import type { WorkflowDetail } from "@/lib/types";
import { ErrorNote, Section, Status } from "../ui";

const ACTIVE = ["QUEUED", "RUNNING", "PAUSED", "AWAITING_APPROVAL", "INTERRUPTED"];
const TOO_LATE = ["final_verify", "report"];

/** Tell the agents something while they work, and see what became of it. */
export function Dialogue({ workflow, onDone }: { workflow: WorkflowDetail; onDone: () => void }) {
  const [text, setText] = useState("");
  const [task, setTask] = useState("");
  const { busy, error, run } = useAction(() => {
    setText("");
    onDone();
  });
  const open = ACTIVE.includes(workflow.status) && !TOO_LATE.includes(workflow.stage);
  if (!open && workflow.instructions.length === 0) return null;
  const numbers = new Map(workflow.tasks.map((t) => [t.id, t.number]));
  return (
    <Section title={open ? "Tell the agents something" : "What you told the agents"}>
      {workflow.instructions.length > 0 && (
        <ul className="list">
          {workflow.instructions.map((i) => (
            <li key={i.id}>
              <div className="row spread">
                <span className="prose">
                  {i.task_id && <span className="muted">{`Task ${numbers.get(i.task_id) ?? ""}: `}</span>}
                  {i.text}
                </span>
                <Status
                  value={i.done === null ? "QUEUED" : i.done ? "COMPLETED" : "FAILED"}
                  label={i.done === null ? (open ? "Passed on" : "Not confirmed") : i.done ? "Done" : "Not done"}
                />
              </div>
              {i.outcome && <p className="muted small prose">{i.outcome}</p>}
            </li>
          ))}
        </ul>
      )}
      {open && (
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            void run(() => api(`/workflows/${workflow.id}/messages`, "POST", { text, task_id: task || null }));
          }}
        >
          <label className="field short">
            <span>They read it before their next step. What was finished already is changed afterwards.</span>
            <textarea required maxLength={4000} value={text} placeholder="Use SQLite instead." onChange={(e) => setText(e.target.value)} />
          </label>
          <div className="row spread">
            <label className="row small">
              <span className="muted">For</span>
              <select className="inline" value={task} onChange={(e) => setTask(e.target.value)}>
                <option value="">everybody</option>
                {workflow.tasks.map((t) => <option key={t.id} value={t.id}>{`task ${t.number}: ${t.title}`.slice(0, 80)}</option>)}
              </select>
            </label>
            <button className="button" disabled={busy || !text.trim()}>Send</button>
          </div>
          <ErrorNote>{error}</ErrorNote>
        </form>
      )}
    </Section>
  );
}
