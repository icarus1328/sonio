"use client";

import { agentName } from "@/lib/agents";
import { criticalPath } from "@/lib/format";
import type { Decision, Task, WorkflowDetail } from "@/lib/types";
import { Empty, Section, Status } from "../ui";

function taskFacts(task: Task, all: Task[], critical: boolean): string {
  const needs = all.filter((t) => task.depends_on.includes(t.id)).map((t) => t.number).sort((a, b) => a - b);
  return [
    agentName(task.role),
    needs.length > 0 && `after ${needs.join(", ")}`,
    critical && "on the critical path",
    task.attempts > 0 && `${task.attempts} ${task.attempts === 1 ? "repair" : "repairs"}`,
  ]
    .filter(Boolean)
    .join(", ");
}

function TaskRow({ task, workflow, critical }: { task: Task; workflow: WorkflowDetail; critical: boolean }) {
  const evidence = workflow.evidence.filter((e) => e.task_id === task.id).at(-1);
  return (
    <li>
      <details className="entry">
        <summary>
          <span className="head">
            <span>
              <span className="num muted">{task.number}</span> <strong>{task.title}</strong>
            </span>
            <Status value={task.state} />
          </span>
          <span className="muted small sub">{taskFacts(task, workflow.tasks, critical)}</span>
        </summary>
        <div className="stack body">
          <p className="prose">{task.description}</p>
          <p className="small">
            <span className="muted">Files: </span>
            <code>{task.owned_paths.join(", ")}</code>
          </p>
          {evidence ? (
            <div>
              <h3>Evidence</h3>
              <ul className="small">
                {evidence.checks.map((c) => (
                  <li key={c.name}>
                    {c.name}: {c.status.replace("_", " ")}. <span className="muted">{c.detail.slice(0, 300)}</span>
                  </li>
                ))}
                {evidence.commit_sha && (
                  <li>
                    Commit <code>{evidence.commit_sha.slice(0, 10)}</code>
                  </li>
                )}
              </ul>
            </div>
          ) : (
            <p className="muted small">No evidence recorded yet.</p>
          )}
          {task.last_error && <pre className="output">{task.last_error}</pre>}
        </div>
      </details>
    </li>
  );
}

function Requirements({ workflow }: { workflow: WorkflowDetail }) {
  if (workflow.requirements.length === 0) return <Empty>The request has not been analysed yet.</Empty>;
  return (
    <ul className="list">
      {workflow.requirements.map((r) =>
        r.kind === "functional" ? (
          <li key={r.id}>
            <strong>{r.title}</strong>
            <p>{r.description}</p>
            <ul className="small muted">
              {workflow.criteria
                .filter((c) => c.requirement_id === r.id)
                .map((c) => (
                  <li key={c.id}>{c.statement}</li>
                ))}
            </ul>
          </li>
        ) : (
          <li key={r.id} className="small">
            <span className="muted">{r.title}: </span>
            {r.description}
          </li>
        ),
      )}
    </ul>
  );
}

export function Plan({ workflow, decisions }: { workflow: WorkflowDetail; decisions: Decision[] }) {
  const critical = criticalPath(workflow.tasks);
  return (
    <div className="halves">
      <Section title="Tasks">
        {workflow.tasks.length === 0 && <Empty>The plan has not been made yet.</Empty>}
        {workflow.milestones.map((m) => {
          const tasks = workflow.tasks.filter((t) => t.milestone_id === m.id);
          return tasks.length === 0 ? null : (
            <div key={m.id} className="stack">
              <h3>{m.title}</h3>
              <ul className="list">
                {tasks.map((t) => (
                  <TaskRow key={t.id} task={t} workflow={workflow} critical={critical.has(t.id)} />
                ))}
              </ul>
            </div>
          );
        })}
      </Section>
      <div className="stack wide">
        <Section title="Requirements">
          <Requirements workflow={workflow} />
        </Section>
        {workflow.architecture && (
          <Section title="Architecture">
            <p className="prose">{workflow.architecture.overview}</p>
            <ul className="list">
              {workflow.architecture.modules.map((m) => (
                <li key={m.path}>
                  <code>{m.path}</code>
                  <p>{m.purpose}</p>
                  {m.public_interface.map((s, i) => (
                    <pre key={i} className="muted">
                      {s}
                    </pre>
                  ))}
                </li>
              ))}
            </ul>
          </Section>
        )}
        {decisions.length > 0 && (
          <Section title="Architecture decisions in this project">
            <ul className="list">
              {decisions.map((d) => (
                <li key={d.id}>
                  <strong>{`${d.number}. ${d.title}`}</strong>
                  <p>{d.decision}</p>
                  <p className="muted small">
                    {d.context} {d.consequences}
                  </p>
                  {d.alternatives.length > 0 && <p className="muted small">Considered: {d.alternatives.join("; ")}</p>}
                </li>
              ))}
            </ul>
          </Section>
        )}
      </div>
    </div>
  );
}
