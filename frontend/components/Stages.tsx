"use client";

import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import type { BuildStage } from "@/lib/types";
import { ErrorNote, Status } from "./ui";

const ACTIVE = ["QUEUED", "RUNNING", "PAUSED", "AWAITING_APPROVAL", "INTERRUPTED"];

function state(stage: BuildStage): string {
  if (!stage.status) return "WAITING";
  if (stage.status !== "COMPLETED") return stage.status;
  return stage.verdict ?? "COMPLETED";
}

/** An application that is built one user story after the other: where it is, and going on after a stop. */
export function Stages({
  projectId, stages, busy, current, onChoose, onDone,
}: {
  projectId: string; stages: BuildStage[]; busy: boolean; current: string | null;
  onChoose: (workflowId: string) => void; onDone: () => void;
}) {
  const { busy: sending, error, run } = useAction(onDone);
  if (!stages.length) return null;
  const built = stages.filter((s) => s.merged).length;
  const next = stages.find((s) => !s.status || s.status === "FAILED" || s.status === "CANCELLED");
  const waits = stages.find((s) => s.status === "COMPLETED" && !s.merged);
  return (
    <section className="stack" aria-label="Stages">
      <div className="row spread">
        <h2>{`Stages: ${built} of ${stages.length} built`}</h2>
        {!busy && next && !waits && (
          <button className="button primary" disabled={sending} onClick={() => run(() => api(`/projects/${projectId}/stages/continue`, "POST"))}>
            {next.status ? `Build stage ${next.number} again` : `Build stage ${next.number}`}
          </button>
        )}
      </div>
      {waits && !busy && (
        <div className="stack" role="group" aria-label="Your decision">
          <p className="small">
            {`Stage ${waits.number} is finished but was not merged, because the verify agent did not confirm everything. Merge it as it is, or build the stage again.`}
          </p>
          {!!waits.unconfirmed?.length && (
            <ul className="small" aria-label="Not confirmed">
              {waits.unconfirmed.map((c) => (
                <li key={c.number}>
                  <strong>{`AC ${c.number}: `}</strong>{c.statement}
                  {c.evidence && <div className="muted">{c.evidence}</div>}
                </li>
              ))}
            </ul>
          )}
          <div className="row">
            <button className="button primary" disabled={sending} onClick={() => run(() => api(`/workflows/${waits.workflow_id}/accept`, "POST"))}>
              {`Merge stage ${waits.number} as it is`}
            </button>
            <button className="button" disabled={sending} onClick={() => run(() => api(`/projects/${projectId}/stages/continue?again=true`, "POST"))}>
              {`Build stage ${waits.number} again`}
            </button>
          </div>
        </div>
      )}
      <ol className="stages">
        {stages.map((s) => (
          <li key={s.number} data-current={s.workflow_id === current && !!current}>
            <span className="muted num">{s.number}</span>
            {s.workflow_id ? (
              <button className="link" onClick={() => onChoose(s.workflow_id!)}>{s.title}</button>
            ) : (
              <span>{s.title}</span>
            )}
            <span className="muted small num">{`${s.criteria} checks`}</span>
            <Status value={state(s)} label={ACTIVE.includes(s.status ?? "") ? undefined : s.merged ? undefined : s.status === "COMPLETED" ? "Not merged" : undefined} />
          </li>
        ))}
      </ol>
      <ErrorNote>{error}</ErrorNote>
    </section>
  );
}
