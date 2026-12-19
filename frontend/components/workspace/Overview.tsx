"use client";

import { useEffect, useRef } from "react";
import { API, api } from "@/lib/api";
import { clock, PHASES, phaseIndex, STAGE_TEXT, tone, words } from "@/lib/format";
import { useAction } from "@/lib/hooks";
import type { Approval, PlatformEvent, WorkflowDetail } from "@/lib/types";
import { Empty, ErrorNote, Section, Status } from "../ui";

export function Phases({ workflow }: { workflow: WorkflowDetail }) {
  const at = phaseIndex(workflow);
  const busy = workflow.agent_runs?.filter((r) => r.status === "RUNNING") ?? [];
  const text = busy.length > 1 ? `${busy.length} agents at work: ${busy.map((r) => r.purpose).join(", ")}` : STAGE_TEXT[workflow.stage] ?? words(workflow.stage);
  return (
    <div className="stack">
      <ol className="phases" aria-label="Phases">
        {PHASES.map((p, i) => (
          <li
            key={p.name}
            data-state={i < at ? "done" : i === at ? "now" : "next"}
            data-tone={tone(workflow.status)}
            aria-current={i === at ? "step" : undefined}
          >
            {p.name}
          </li>
        ))}
      </ol>
      {workflow.status !== "COMPLETED" && <p className="muted small">{text}</p>}
    </div>
  );
}

export function ApprovalCard({ approval, onDone }: { approval: Approval; onDone: () => void }) {
  const { busy, error, run } = useAction(onDone);
  const decide = (approved: boolean) => run(() => api(`/approvals/${approval.id}`, "POST", { approved }));
  return (
    <div className="notice stack" data-tone="warn">
      <h2>{approval.title}</h2>
      <p>
        {approval.kind.startsWith("package")
          ? "These packages are not on the approved list. They will be downloaded from PyPI or npm and project code can use them."
          : "Check the requirements, architecture and tasks in the Plan tab. Open a task there to choose who does it, or to let several agents compete. Coding starts when you approve."}
      </p>
      {approval.details.packages && <code>{approval.details.packages.join(", ")}</code>}
      <div className="row">
        <button className="button primary" disabled={busy} onClick={() => decide(true)}>
          Approve
        </button>
        <button className="button danger" disabled={busy} onClick={() => decide(false)}>
          {approval.kind === "plan" ? "Reject and cancel" : "Reject"}
        </button>
      </div>
      <ErrorNote>{error}</ErrorNote>
    </div>
  );
}

export function Activity({ events, connected }: { events: PlatformEvent[]; connected: boolean }) {
  const box = useRef<HTMLUListElement>(null);
  const follow = useRef(true);
  useEffect(() => {
    if (follow.current && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [events]);
  return (
    <Section
      title="Activity"
      aside={<Status value={connected ? "RUNNING" : "FAILED"} label={connected ? "Live" : "Reconnecting"} />}
    >
      <ul
        className="list activity"
        ref={box}
        tabIndex={0}
        aria-label="Activity log"
        onScroll={(e) => {
          const el = e.currentTarget;
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
        }}
      >
        {events.map((e) => (
          <li key={e.id} data-kind={e.type === "workflow.stage" ? "stage" : undefined}>
            <time className="muted num" dateTime={e.at}>
              {clock(e.at)}
            </time>
            <span data-tone={e.level === "error" ? "bad" : e.level === "warning" ? "warn" : undefined}>{e.message}</span>
          </li>
        ))}
      </ul>
    </Section>
  );
}

export function Criteria({ workflow }: { workflow: WorkflowDetail }) {
  if (workflow.criteria.length === 0) return <Empty>Acceptance criteria appear once the request has been analysed.</Empty>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th className="right">#</th>
            <th>Criterion</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {workflow.criteria.map((c) => (
            <tr key={c.id}>
              <td className="right num muted">{c.number}</td>
              <td>
                {c.statement}
                {c.evidence && <div className="muted small wrap">{c.evidence}</div>}
                {c.evidence && !c.cited?.length && <div className="small"><strong>No evidence</strong></div>}
                {!!c.cited?.length && (
                  <details className="small">
                    <summary>{`Evidence: ${c.cited.length} recorded ${c.cited.length === 1 ? "call" : "calls"}`}</summary>
                    {c.cited.map((call, n) => (
                      <div key={n}>
                        <code>{call.input}</code>
                        <pre className="wrap">{call.output.trim() || "(no output)"}</pre>
                      </div>
                    ))}
                  </details>
                )}
              </td>
              <td>
                <Status value={c.status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Overview({ workflow, events, connected }: { workflow: WorkflowDetail; events: PlatformEvent[]; connected: boolean }) {
  const verified = workflow.criteria.filter((c) => c.status === "VERIFIED").length;
  const serious = workflow.findings.filter((f) => f.status === "open" && ["high", "critical"].includes(f.severity));
  const final = workflow.evidence.filter((e) => e.task_id === null).at(-1);
  return (
    <div className="split">
      <div className="stack wide">
        <Section title="Request">
          <p className="prose">{workflow.request}</p>
        </Section>
        <Section
          title="Acceptance criteria"
          aside={workflow.verdict && <span className="muted small num">{`${verified} of ${workflow.criteria.length} verified`}</span>}
        >
          <Criteria workflow={workflow} />
        </Section>
        {workflow.trial && (
          <Section title="Trial run" aside={<code className="muted">{workflow.trial.kind === "web" ? "in a browser" : workflow.trial.program.includes(" ") ? workflow.trial.program : `python -m ${workflow.trial.program}`}</code>}>
            <ErrorNote>{workflow.trial.error}</ErrorNote>
            <ul className="list">
              {workflow.trial.scenarios.map((s, i) => (
                <li key={i}>
                  <div className="row spread">
                    <span className="wrap">{s.demand}</span>
                    <Status value={s.status} label={s.status === "dismissed" ? "Not counted" : undefined} />
                  </div>
                  {s.reason && <p className="muted small">{s.reason}</p>}
                  {s.protocol && (
                    <details className="small">
                      <summary>What happened</summary>
                      <pre className="output">{s.protocol}</pre>
                    </details>
                  )}
                </li>
              ))}
            </ul>
            {workflow.picture && (
              // The address changes with the check, or the browser would keep showing the old picture.
              <img className="page-picture" src={`${API}/workflows/${workflow.id}/picture?at=${workflow.agent_runs.length}`} alt="The page after the last check" />
            )}
          </Section>
        )}
        {serious.length > 0 && (
          <Section title="Open serious findings">
            <ul className="list">
              {serious.map((f) => (
                <li key={f.id}>
                  <Status value={f.severity} /> <code>{f.path}</code>
                  <div className="prose">{f.message}</div>
                </li>
              ))}
            </ul>
          </Section>
        )}
        {final && (
          <Section title="Final verification">
            <ul className="list">
              {final.checks.map((c) => (
                <li key={c.name}>
                  <Status value={c.status} label={`${c.name}: ${c.status.replace("_", " ")}`} />
                  <div className="muted small prose">{c.detail}</div>
                </li>
              ))}
              {final.commit_sha && (
                <li className="small muted">
                  Commit <code>{final.commit_sha.slice(0, 10)}</code>
                  {workflow.deliverable && (
                    <>
                      , report in <code>{workflow.deliverable.path}</code>
                    </>
                  )}
                </li>
              )}
            </ul>
          </Section>
        )}
      </div>
      <Activity events={events} connected={connected} />
    </div>
  );
}
