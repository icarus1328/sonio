"use client";

import Link from "next/link";
import { Suspense } from "react";
import { DeleteProject } from "@/components/DeleteProject";
import { NewWork } from "@/components/NewWork";
import { HealthStrip, Instruments } from "@/components/SystemPanel";
import { Empty, ErrorNote, Section, Status } from "@/components/ui";
import { Activity } from "@/components/workspace/Overview";
import { day, elapsed, STAGE_TEXT, words } from "@/lib/format";
import { useApi, useEvents, useNow } from "@/lib/hooks";
import type { Project } from "@/lib/types";

function Outcome({ project }: { project: Project }) {
  const w = project.latest_workflow;
  if (!w) return <Status value="none" label="No work yet" />;
  return <Status value={w.status === "COMPLETED" && w.verdict ? w.verdict : w.status} />;
}

function timing(project: Project, now: number): string {
  const w = project.latest_workflow;
  if (!w?.started_at) return `Created ${day(project.created_at)}`;
  const stage = w.status === "RUNNING" ? `${STAGE_TEXT[w.stage] ?? words(w.stage)}, ` : "";
  return `${stage}${elapsed(w, now)}, started ${day(w.started_at)}`;
}

export default function CommandCentre() {
  const { events, version, connected } = useEvents();
  const { data, error, reload } = useApi<Project[]>("/projects", version);
  const now = useNow(data?.some((p) => p.latest_workflow?.status === "RUNNING") ?? false);
  return (
    <div className="stack wide">
      <h1 className="hidden">Command Centre</h1>
      <Instruments />
      <div className="deck">
        <Section title="Start new work">
          <Suspense>
            <NewWork />
          </Suspense>
        </Section>
        <Section title="Projects">
          <ErrorNote>{error}</ErrorNote>
          {data?.length === 0 && <Empty>No projects yet. Describe one to begin.</Empty>}
          {data && data.length > 0 && (
            <ul className="list" tabIndex={0} aria-label="Projects">
              {data.map((p) => (
                <li key={p.id} className="with-action">
                  <Link className="item" href={`/projects/${p.id}`}>
                    <span className="row spread">
                      <strong className="wrap">{p.name}</strong>
                      <Outcome project={p} />
                    </span>
                    <span className="muted small clip">{p.latest_workflow?.request ?? p.objective}</span>
                    <span className="muted small num">{timing(p, now)}</span>
                  </Link>
                  <DeleteProject project={p} onDone={reload} />
                </li>
              ))}
            </ul>
          )}
        </Section>
        <Activity events={events} connected={connected} />
      </div>
      <HealthStrip />
    </div>
  );
}
