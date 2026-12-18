"use client";

import { useState } from "react";
import { runName } from "@/lib/agents";
import { clock, duration, tone, words } from "@/lib/format";
import { useNow } from "@/lib/hooks";
import type { AgentRun, WorkflowDetail } from "@/lib/types";

const STEPS = [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 240, 480, 1440]; // minutes between two marks
const PAUSE = 10 * 60_000; // a longer time without any agent is cut out, or the runs would shrink to dots

const label = (minutes: number) => (minutes < 1 ? `${minutes * 60} s` : minutes < 120 ? `${minutes} min` : `${minutes / 60} h`);

/** When every agent worked, on one common time axis. The Agents tab has the same runs as a list. */
export function Timeline({ workflow }: { workflow: WorkflowDetail }) {
  const runs = workflow.agent_runs;
  const now = useNow(runs.some((r) => r.status === "RUNNING"));
  const [pointed, setPointed] = useState<AgentRun | null>(null);
  const from = (r: AgentRun) => Date.parse(r.created_at);
  // After a crash the end is stored at the next start, which can be days later. Nobody knows when it really ended.
  const lost = (r: AgentRun) => r.status === "INTERRUPTED";
  const to = (r: AgentRun) =>
    lost(r) ? from(r) : r.finished_at ? Date.parse(r.finished_at) : r.status === "RUNNING" ? Math.max(now, from(r)) : from(r);
  if (runs.length === 0) return <p className="muted">The timeline begins when the first agent starts.</p>;

  const start = Math.min(...runs.map(from));
  const pauses: { at: number; length: number }[] = [];
  let reached = start;
  for (const r of [...runs].sort((a, b) => from(a) - from(b))) {
    if (from(r) - reached > PAUSE) pauses.push({ at: reached, length: from(r) - reached });
    reached = Math.max(reached, to(r));
  }
  /** Time since the start, without the pauses. */
  const worked = (time: number) => time - start - pauses.filter((p) => p.at < time).reduce((sum, p) => sum + p.length, 0);
  const length = Math.max(worked(reached), 15_000);
  const at = (time: number) => `${(100 * time) / length}%`;
  const minutes = length / 60_000;
  const step = STEPS.find((s) => minutes / s <= 6) ?? Math.ceil(minutes / 6 / 1440) * 1440;
  const marks = Array.from({ length: Math.floor(minutes / step) + 1 }, (_, i) => i * step).filter((m) => m / minutes < 0.95);
  const took = (r: AgentRun) => (lost(r) ? "end unknown" : duration(to(r) - from(r)));
  // Several agents of one role can work at the same time. Each of them gets a lane, or they would cover each other.
  const lanes: { role: string; number: number; runs: AgentRun[] }[] = [];
  for (const role of new Set(runs.map((r) => r.role))) { // in the order of their first run
    const mine: AgentRun[][] = [];
    for (const r of runs.filter((x) => x.role === role).sort((a, b) => from(a) - from(b))) {
      const free = mine.find((lane) => lane.every((x) => to(x) <= from(r)));
      if (free) free.push(r);
      else mine.push([r]);
    }
    lanes.push(...mine.map((lane, i) => ({ role, number: i + 1, runs: lane })));
  }
  const most = Math.max(...runs.map((r) => runs.filter((x) => from(x) <= from(r) && to(x) > from(r)).length));
  const shown = pointed && runs.find((r) => r.id === pointed.id);
  return (
    <div className="timeline">
      <div className="lanes" role="group" aria-label="Timeline of the agents" onMouseLeave={() => setPointed(null)}>
        {lanes.map(({ number, runs: mine }) => {
          const known = runName(mine[0]!);
          const name = number > 1 ? `${known} ${number}` : known;
          const total = mine.reduce((sum, r) => sum + to(r) - from(r), 0);
          return (
            <div key={name} style={{ display: "contents" }}>
              <div className="who" data-now={mine.some((r) => r.status === "RUNNING")}>
                <span className="clip" title={name}>{name}</span>
                <span className="muted num small">{duration(Math.round(total / 1000) * 1000)}</span>
              </div>
              <div className="lane">
                {mine.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    className="run"
                    data-state={r.status === "RUNNING" ? "now" : r.status === "FINISHED" ? "done" : "other"}
                    data-tone={tone(r.status)}
                    style={{ left: at(worked(from(r))), width: `${(100 * (to(r) - from(r))) / length}%` }}
                    aria-label={`${runName(r)}: ${r.purpose}, ${words(r.status)}, ${took(r)}`}
                    onMouseEnter={() => setPointed(r)}
                    onFocus={() => setPointed(r)}
                    onClick={() => setPointed(r)}
                  />
                ))}
              </div>
            </div>
          );
        })}
        <div className="axis num" aria-hidden="true">
          {pauses.map((p) => (
            <i key={p.at} style={{ left: at(worked(p.at)) }} />
          ))}
          {marks.map((m) => (
            <span key={m} style={{ left: at(m * 60_000) }}>
              {m === 0 ? clock(new Date(start).toISOString()).slice(0, 5) : label(m)}
            </span>
          ))}
        </div>
      </div>
      <p className="muted small num">
        {shown
          ? `${runName(shown)}: ${shown.purpose}. ${words(shown.status)}, ${took(shown)}, started ${clock(shown.created_at)}.`
          : `${runs.length} ${runs.length === 1 ? "run" : "runs"}${most > 1 ? `, up to ${most} at the same time` : ""}. Point at one to see what it was.${
              pauses.length ? ` Pauses are not drawn: ${duration(pauses.reduce((sum, p) => sum + p.length, 0))}, at the dashed ${pauses.length === 1 ? "line" : "lines"}.` : ""
            }`}
      </p>
    </div>
  );
}
