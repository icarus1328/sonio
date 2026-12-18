"use client";

import { useParams } from "next/navigation";
import { useState } from "react";
import { Empty, ErrorNote, Status } from "@/components/ui";
import { RunProgram } from "@/components/RunProgram";
import { Core } from "@/components/Core";
import { TeamChoice } from "@/components/TeamChoice";
import { ProjectSettings } from "@/components/ProjectSettings";
import { Spent } from "@/components/Spent";
import { Timeline } from "@/components/workspace/Timeline";
import { Changes, Files } from "@/components/workspace/Code";
import { Agents, Execution } from "@/components/workspace/Execution";
import { Stages } from "@/components/Stages";
import { Live } from "@/components/workspace/Live";
import { ApprovalCard, Overview, Phases } from "@/components/workspace/Overview";
import { Dialogue } from "@/components/workspace/Dialogue";
import { Plan } from "@/components/workspace/Plan";
import { PullRequest } from "@/components/PullRequest";
import { API, api } from "@/lib/api";
import { day, elapsed, words } from "@/lib/format";
import { useAction, useApi, useEvents, useNow } from "@/lib/hooks";
import type { ProjectDetail, WorkflowDetail } from "@/lib/types";

const TABS = ["Overview", "Plan", "Agents", "Execution", "Changes", "Files"] as const;
const ACTIVE = ["QUEUED", "RUNNING", "PAUSED", "AWAITING_APPROVAL", "INTERRUPTED"];

interface ControlsProps { workflow: WorkflowDetail; baseBranch: string; fromGitHub: boolean; onDone: () => void }

function Controls({ workflow, baseBranch, fromGitHub, onDone }: ControlsProps) {
  const { busy, error, run } = useAction(onDone);
  const act = (action: string) => void run(() => api(`/workflows/${workflow.id}/${action}`, "POST"));
  const { status } = workflow;
  const pausing = workflow.control_request === "pause";
  const verified = workflow.verdict === "VERIFIED";
  const cancel = () => {
    if (confirm("Cancel this work? It cannot be resumed afterwards.")) act("cancel");
  };
  const merge = () => {
    const doubt = `This work is ${words(workflow.verdict ?? "NOT_VERIFIED").toLowerCase()}. Merge it anyway?`;
    if (verified || confirm(doubt)) act("accept");
  };
  return (
    <div className="row">
      {(status === "RUNNING" || status === "QUEUED") && (
        <button className="button" disabled={busy || pausing} onClick={() => act("pause")}>
          {pausing ? "Pausing after this step" : "Pause"}
        </button>
      )}
      {(status === "PAUSED" || status === "INTERRUPTED") && (
        <button className="button primary" disabled={busy} onClick={() => act("resume")}>
          Resume
        </button>
      )}
      {status === "FAILED" && (
        <button className="button primary" disabled={busy} onClick={() => act("resume")}>
          Retry from the last step
        </button>
      )}
      {ACTIVE.includes(status) && (
        <button className="button danger" disabled={busy} onClick={cancel}>
          Cancel
        </button>
      )}
      {status === "COMPLETED" && !workflow.merged_commit && (
        <button className={verified ? "button primary" : "button"} disabled={busy} onClick={merge}>
          Merge into {baseBranch}
        </button>
      )}
      {workflow.deliverable && (
        <a className="button" href={`${API}/workflows/${workflow.id}/proof`} target="_blank" rel="noreferrer">
          Proof report
        </a>
      )}
      {status === "COMPLETED" && fromGitHub && <PullRequest workflowId={workflow.id} url={workflow.pull_request} onDone={onDone} />}
      {workflow.merged_commit && <span className="muted small">Merged into {baseBranch}</span>}
      <ErrorNote>{error}</ErrorNote>
    </div>
  );
}

function NextRequest({ project, onDone }: { project: ProjectDetail; onDone: () => void }) {
  const [team, setTeam] = useState(project.settings);
  const [request, setRequest] = useState("");
  const { busy, error, run } = useAction(() => {
    setRequest("");
    onDone();
  });
  return (
    <details>
      <summary>Start more work in this project</summary>
      <form
        className="panel stack"
        style={{ marginTop: 12 }}
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            await api(`/projects/${project.id}/settings`, "PATCH", team);
            await api(`/projects/${project.id}/workflows`, "POST", { request });
          });
        }}
      >
        <label className="field">
          <span>What should change?</span>
          <textarea
            required
            minLength={10}
            value={request}
            onChange={(e) => setRequest(e.target.value)}
            placeholder="Add a feature, fix a defect, or refactor a module."
          />
        </label>
        <TeamChoice value={team} onChange={setTeam} />
        <div className="row spread">
          <span className="muted small">New work starts from the main branch. Merge finished work first to include it.</span>
          <button className="button primary" disabled={busy}>
            Start work
          </button>
        </div>
        <ErrorNote>{error}</ErrorNote>
      </form>
    </details>
  );
}

export default function Workspace() {
  const { id } = useParams<{ id: string }>();
  const { events, version, connected } = useEvents(id);
  const project = useApi<ProjectDetail>(`/projects/${id}`, version);
  const [chosen, setChosen] = useState<string | null>(null);
  const workflowId = chosen ?? project.data?.workflows[0]?.id ?? null;
  const loaded = useApi<WorkflowDetail>(workflowId ? `/workflows/${workflowId}` : null, version);
  const [tab, setTab] = useState<(typeof TABS)[number]>("Overview");
  const w = loaded.data;
  const now = useNow(w?.status === "RUNNING");
  const reload = () => {
    setChosen(null);
    project.reload();
    loaded.reload();
  };

  if (!project.data) return project.error ? <ErrorNote>{project.error}</ErrorNote> : <p className="muted">Loading</p>;
  const p = project.data;
  const busy = p.workflows.some((x) => ACTIVE.includes(x.status));
  return (
    <div className="stack wide">
      <header className="stack">
        <div className="row spread">
          <div>
            <h1>{p.name}</h1>
            <code className="muted">{p.workspace}</code>
            {p.sources.length > 0 && (
              <ul className="sources small">
                {p.sources.map((s) => (
                  <li key={s.location}>
                    {s.folder && <span>{s.folder}</span>}
                    {s.location.startsWith("https://") ? (
                      <a className="link" href={s.location} target="_blank" rel="noreferrer">
                        {s.location.replace("https://github.com/", "")}
                      </a>
                    ) : (
                      <span className="muted">{s.location}</span>
                    )}
                    <span className="muted num">{`${s.branch}, ${s.commit.slice(0, 7)}`}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {w && (
            <div className="row">
              <Status value={w.status === "COMPLETED" && w.verdict ? w.verdict : w.status} />
              <span className="muted small num">{elapsed(w, now)}</span>
              {w.spent && w.agent_runs.length > 0 && <Spent spent={w.spent} settings={p.settings} />}
              {!busy && <RunProgram projectId={id} projectName={p.name} />}
              <Controls workflow={w} baseBranch={p.base_branch} fromGitHub={p.sources.some((s) => s.location.startsWith("https://github.com/"))} onDone={reload} />
            </div>
          )}
        </div>
        {p.workflows.length > 1 && (
          <label className="row small">
            <span className="muted">Work</span>
            <select className="inline" value={workflowId ?? ""} onChange={(e) => setChosen(e.target.value)}>
              {p.workflows.map((x) => (
                <option key={x.id} value={x.id}>{`${day(x.created_at)}: ${x.request.slice(0, 70)}`}</option>
              ))}
            </select>
          </label>
        )}
      </header>
      <ErrorNote>{project.error ?? loaded.error}</ErrorNote>
      <Stages projectId={id} stages={p.stages ?? []} busy={busy} current={workflowId} onChoose={setChosen} onDone={reload} />
      {w && w.status === "RUNNING" && (
        <div className="running">
          <Core active />
          <Phases workflow={w} />
        </div>
      )}
      {w && w.status === "RUNNING" && <Live workflowId={w.id} />}
      {w && w.status !== "RUNNING" && <Phases workflow={w} />}
      {w && <Timeline workflow={w} />}
      {w && <ErrorNote>{w.error}</ErrorNote>}
      {w?.approvals
        .filter((a) => a.status === "pending")
        .map((a) => <ApprovalCard key={a.id} approval={a} onDone={reload} />)}
      {w && <Dialogue key={w.id} workflow={w} onDone={reload} />}
      {!workflowId && <Empty>No work has been started in this project.</Empty>}
      {!busy && <NextRequest project={p} onDone={reload} />}
      <ProjectSettings key={JSON.stringify(p.settings)} project={p} onDone={reload} />
      {w && (
        <>
          <div className="tabs" role="tablist" aria-label="Workspace">
            {TABS.map((t) => (
              <button key={t} role="tab" aria-selected={t === tab} onClick={() => setTab(t)}>
                {t}
              </button>
            ))}
          </div>
          <div role="tabpanel" aria-label={tab}>
            {tab === "Overview" && (
              <Overview workflow={w} events={events.filter((e) => e.workflow_id === w.id)} connected={connected} />
            )}
            {tab === "Plan" && <Plan workflow={w} decisions={p.decisions} onDone={reload} />}
            {tab === "Agents" && <Agents workflow={w} />}
            {tab === "Execution" && <Execution workflow={w} />}
            {tab === "Changes" && <Changes workflow={w} version={version} />}
            {tab === "Files" && <Files projectId={id} version={version} />}
          </div>
        </>
      )}
    </div>
  );
}
