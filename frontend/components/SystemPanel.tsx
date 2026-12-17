"use client";

import { type ReactNode, useEffect, useState } from "react";
import { useApi } from "@/lib/hooks";
import type { Health, ModelList, Resources } from "@/lib/types";
import { Core } from "./Core";
import { ErrorNote, Section } from "./ui";

const EVERY_MS = 3000;
const SPAN_MS = 5 * 60_000;
type Sample = { at: number; gpu: number | null; ram: number };
let history: Sample[] = []; // kept outside, so that it survives a visit to another screen

/** A trace of the last five minutes, as far as it was measured. Where nothing was measured there is a gap. */
function Spark({ samples, value }: { samples: Sample[]; value: (s: Sample) => number | null }) {
  const end = samples.at(-1)?.at ?? 0;
  const lines: { x: number; y: number }[][] = [];
  let before: number | null = null;
  for (const s of samples) {
    const share = value(s);
    if (share !== null) {
      const point = { x: 100 - (100 * (end - s.at)) / SPAN_MS, y: (1 - share) * 100 };
      if (before !== null && s.at - before < 3 * EVERY_MS) lines[lines.length - 1]!.push(point);
      else lines.push([point]);
    }
    before = share === null ? null : s.at;
  }
  return (
    <svg className="spark" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      <path className="base" d="M0 100H100" />
      {lines.map((line) => {
        const path = line.map((p) => `${p.x},${p.y}`).join("L");
        return (
          <g key={line[0]!.x}>
            <path className="area" d={`M${line[0]!.x},100L${path}L${line.at(-1)!.x},100Z`} />
            <path className="line" d={`M${path}`} />
          </g>
        );
      })}
    </svg>
  );
}

function Readout({ side, title, used, total, samples, value, children }: {
  side: "left" | "right"; title: string; used: number | null; total: number | null; samples: Sample[]; value: (s: Sample) => number | null; children?: ReactNode;
}) {
  return (
    <div className={`readout ${side}`}>
      <h2>{title}</h2>
      <div className="figure num">
        <strong>{used === null ? "–" : (used / 1024).toFixed(1)}</strong>
        {total !== null && <span className="muted">{`of ${(total / 1024).toFixed(1)} GB`}</span>}
      </div>
      <Spark samples={samples} value={value} />
      {children}
    </div>
  );
}

/** The model and the two memories that limit it. */
export function Instruments() {
  const { data, error } = useApi<Resources>("/resources", 0, EVERY_MS);
  const models = useApi<ModelList>("/models");
  const r = error ? null : data; // without a connection the last values are no longer true
  const gpu = r?.gpus[0];
  const ramUsed = r ? r.ram_total_mb - r.ram_available_mb : null;
  const [samples, setSamples] = useState<Sample[]>([]);
  useEffect(() => {
    if (!r) return;
    const at = Date.now();
    const measured = r.gpus[0];
    const sample = { at, gpu: measured ? measured.used_mb / measured.total_mb : null, ram: 1 - r.ram_available_mb / r.ram_total_mb };
    history = [...history.filter((s) => at - s.at < SPAN_MS), sample];
    setSamples(history);
  }, [r]);
  const active = r?.inference.active[0];
  const calls = r?.inference.active.length ?? 0;
  const waiting = r?.inference.waiting.length ?? 0;
  const standard = models.data?.assignments.find((a) => a.role === "default");
  const model = models.data?.models.find((m) => m.id === standard?.model_id);
  return (
    <section className="hero" aria-label="Model and memory">
      <Readout side="left" title="Graphics memory" used={gpu?.used_mb ?? null} total={gpu?.total_mb ?? null} samples={samples} value={(s) => s.gpu}>
        <div className="fact">
          <span className="muted">Model</span>
          <span className="wrap">{active?.model ?? model?.model_ref ?? "none chosen"}</span>
        </div>
      </Readout>
      <Core active={active !== undefined} left={gpu ? gpu.used_mb / gpu.total_mb : 0} right={r ? (ramUsed ?? 0) / r.ram_total_mb : 0} />
      <Readout side="right" title="System memory" used={ramUsed} total={r?.ram_total_mb ?? null} samples={samples} value={(s) => s.ram}>
        <div className="fact">
          <span className="muted">Waiting for the model</span>
          <span className="num">{r ? waiting : "–"}</span>
        </div>
      </Readout>
      <div className="state">
        <strong>{error ? "No connection" : !r ? "Connecting" : calls > 1 ? `${calls} agents use the model at the same time` : active ? active.label : "Standing by"}</strong>
        <span className="muted num">
          {error ? "The backend does not respond." : active ? `Working for ${Math.round(active.seconds)} s` : r ? "The model is idle." : ""}
        </span>
      </div>
    </section>
  );
}

export function HealthStrip() {
  const { data, error } = useApi<Health>("/health", 0, 15000);
  return (
    <Section title="System health">
      <ErrorNote>{error}</ErrorNote>
      <ul className="checks">
        {data?.checks.map((c) => (
          <li key={c.name}>
            <span className="status" data-tone={c.ok ? "good" : "bad"}>
              {c.name}
            </span>
            <div className="muted wrap">{c.detail}</div>
          </li>
        ))}
      </ul>
    </Section>
  );
}
