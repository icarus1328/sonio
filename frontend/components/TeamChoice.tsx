"use client";

import type { Project } from "@/lib/types";

type Settings = Project["settings"];
export const PARALLEL: Settings = { parallel: 4 };

/** How many agents the lead may have at work at the same time. */
export function TeamChoice({ value, onChange }: { value: Settings; onChange: (value: Settings) => void }) {
  return (
    <div className="stack" style={{ gap: 6 }}>
      <label className="field">
        <span>Agents at the same time</span>
        <select value={value.parallel ?? PARALLEL.parallel} onChange={(e) => onChange({ ...value, parallel: Number(e.target.value) })}>
          {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n === 1 ? "One at a time" : `Up to ${n}`}</option>)}
        </select>
      </label>
      <p className="muted small">
        A lead agent plans the work and hands tasks to other agents. They choose the technology, write and test the code themselves, and a verify agent checks the result.
      </p>
    </div>
  );
}
