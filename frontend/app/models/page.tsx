"use client";

import { useState } from "react";
import { CloudModels } from "@/components/CloudModels";
import { ModelLibrary } from "@/components/ModelLibrary";
import { Empty, ErrorNote, Section, Status } from "@/components/ui";
import { api } from "@/lib/api";
import { day, duration, gb, words } from "@/lib/format";
import { useAction, useApi, useEvents } from "@/lib/hooks";
import type { Evaluation, Model, ModelList } from "@/lib/types";

const PLACEMENT: Record<string, { value: string; label: string }> = {
  gpu: { value: "passed", label: "Fits in GPU" },
  partial: { value: "pending", label: "Partly on CPU" },
  cpu: { value: "pending", label: "CPU only" },
  too_large: { value: "failed", label: "Too large" },
  cloud: { value: "none", label: "Cloud" },
  unknown: { value: "none", label: "Unknown" },
};

function Level({ name, same, levels, value, onChange }: {
  name: string; same: string; levels: string[]; value: string; onChange: (value: string) => void;
}) {
  return (
    <label className="field">
      <span>{name}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{same}</option>
        {levels.map((level) => (
          <option key={level} value={level}>
            {words(level)}
          </option>
        ))}
      </select>
    </label>
  );
}

function Settings({ model, onSaved }: { model: Model; onSaved: () => void }) {
  const [context, setContext] = useState(String(model.context_length));
  const [output, setOutput] = useState(String(model.max_output_tokens));
  const [temperature, setTemperature] = useState(String(model.temperature));
  const known = (level: string | null) => (level && model.thinking_levels.includes(level) ? level : "");
  const [effort, setEffort] = useState(known(model.reasoning_effort));
  const [careful, setCareful] = useState(known(model.careful_effort));
  const [skills, setSkills] = useState(model.use_skills);
  const [edits, setEdits] = useState<string>(model.edit_format ?? "");
  const own = (value: number | null) => (value === null ? "" : String(value));
  const [prices, setPrices] = useState({
    price_input: own(model.price_input), price_output: own(model.price_output),
    price_cache_read: own(model.price_cache_read), price_cache_write: own(model.price_cache_write),
  });
  const listed = model.list_price;
  const price = (key: keyof typeof prices, label: string, list: number | undefined) => (
    <label className="field">
      <span>{label}</span>
      <input
        type="number" min={0} step="any" value={prices[key]}
        placeholder={list === undefined ? "Not known" : String(list)}
        onChange={(e) => setPrices({ ...prices, [key]: e.target.value })}
      />
    </label>
  );
  const { busy, error, run } = useAction(onSaved);
  return (
    <form
      className="panel stack"
      onSubmit={(e) => {
        e.preventDefault();
        void run(() =>
          api(`/models/${model.id}`, "PATCH", {
            context_length: Number(context),
            max_output_tokens: Number(output),
            temperature: Number(temperature),
            use_skills: skills,
            edit_format: edits || null,
            ...(model.cloud ? Object.fromEntries(Object.entries(prices).map(([k, v]) => [k, v.trim() === "" ? null : Number(v)])) : {}),
            ...(model.supports_thinking ? { reasoning_effort: effort || null, careful_effort: careful || null } : {}),
          }),
        );
      }}
    >
      <h3>Settings for {model.model_ref}</h3>
      <div className="row" style={{ alignItems: "end" }}>
        <label className="field">
          <span>Context length</span>
          <input type="number" min={1024} max={model.max_context ?? undefined} step={1024} value={context} onChange={(e) => setContext(e.target.value)} />
        </label>
        <label className="field">
          <span>Longest answer, in tokens</span>
          <input type="number" min={128} value={output} onChange={(e) => setOutput(e.target.value)} />
        </label>
        {!model.cloud && (
          <label className="field">
            <span>Temperature</span>
            <input type="number" min={0} max={2} step={0.05} value={temperature} onChange={(e) => setTemperature(e.target.value)} />
          </label>
        )}
        {model.supports_thinking && (
          <>
            <Level name="Reasoning for writing code" same="Model default" levels={model.thinking_levels} value={effort} onChange={setEffort} />
            <Level name="Reasoning for planning and checking" same="Same as for code" levels={model.thinking_levels} value={careful} onChange={setCareful} />
          </>
        )}
        <label className="field">
          <span>Changes files with</span>
          <select value={edits} onChange={(e) => setEdits(e.target.value)}>
            <option value="">{`By its name (${model.edits_with === "patch" ? "patches" : "replacing text"})`}</option>
            <option value="replace">Replacing text</option>
            <option value="patch">Patches, as OpenAI's models write them</option>
          </select>
        </label>
        <button className="button primary" disabled={busy}>Save</button>
      </div>
      <label className="row small">
        <input type="checkbox" checked={skills} onChange={(e) => setSkills(e.target.checked)} />
        <span>
          Give agents on this model the Superpowers working methods.{" "}
          <span className="muted">Taskforce shows them. They add up to 500 tokens to the instructions. Benchmarks run without them.</span>
        </span>
      </label>
      {model.cloud && (
        <>
          <div className="row" style={{ alignItems: "end" }}>
            {price("price_input", "Price of input, $ for a million tokens", listed?.input)}
            {price("price_output", "Price of output", listed?.output)}
            {price("price_cache_read", "Input read from the cache", listed?.cache_read)}
            {price("price_cache_write", "Input written to the cache", listed?.cache_write)}
          </div>
          <p className="muted small">
            {listed
              ? "Sonio works out the cost of work with these. An empty field uses the list price shown in grey, which can be out of date."
              : "Sonio knows no price for this model, so its work is shown without a cost and a money budget cannot stop it. Enter the prices of the provider."}
          </p>
        </>
      )}
      <p className="muted small">{model.fit.message}</p>
      <ErrorNote>{error}</ErrorNote>
    </form>
  );
}

function Result({ evaluation, name }: { evaluation: Evaluation; name: string }) {
  const passed = evaluation.cases.filter((c) => c.passed).length;
  return (
    <li>
      <details open={evaluation.status === "RUNNING"}>
        <summary>
          <strong>{name}</strong>{" "}
          <span className="num">{evaluation.status === "RUNNING" ? `${evaluation.cases.length} cases done` : `${passed} of ${evaluation.cases.length} passed`}</span>{" "}
          <Status value={evaluation.status} />
          <span className="muted small num" style={{ display: "block" }}>
            {day(evaluation.created_at)}, suite {evaluation.suite_version}
            {evaluation.tokens_per_second !== null && `, ${evaluation.tokens_per_second.toFixed(1)} tokens per second`}
            {evaluation.mean_latency_ms !== null && `, ${duration(Math.round(evaluation.mean_latency_ms))} per answer`}
            {evaluation.peak_gpu_mb !== null && `, GPU memory in use up to ${gb(evaluation.peak_gpu_mb)}`}
            {evaluation.peak_ram_mb !== null && `, system memory up to ${gb(evaluation.peak_ram_mb)}`}
          </span>
        </summary>
        <ErrorNote>{evaluation.error}</ErrorNote>
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table>
            <thead><tr><th>Ability</th><th>Case</th><th>Result</th><th className="right">Time</th><th>What happened</th></tr></thead>
            <tbody>
              {evaluation.cases.map((c) => (
                <tr key={c.id}>
                  <td>{words(c.category)}</td>
                  <td>{words(c.name)}</td>
                  <td><Status value={c.passed ? "passed" : "failed"} /></td>
                  <td className="right num">{duration(c.duration_ms)}</td>
                  <td className="small muted" style={{ overflowWrap: "anywhere" }}>{c.detail.trim().split("\n").at(-1)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </li>
  );
}

export default function ModelLaboratory() {
  const { version } = useEvents();
  const { data, error, reload } = useApi<ModelList>("/models", version);
  const evaluations = useApi<Evaluation[]>("/models/evaluations", version);
  const [editing, setEditing] = useState<string | null>(null);
  const action = useAction(() => {
    reload();
    evaluations.reload();
  });
  const fallback = data?.assignments.find((a) => a.role === "default");
  const running = evaluations.data?.some((e) => e.status === "RUNNING") ?? false;
  const names = new Map(data?.models.map((m) => [m.id, m.model_ref]));
  const benchmark = (m: Model) => {
    const price = `Benchmark ${m.model_ref}? It sends a series of tasks to ${m.cloud}, which may charge your account.`;
    if (!m.cloud || window.confirm(price)) void action.run(() => api(`/models/${m.id}/evaluate`, "POST"));
  };
  const remove = (m: Model) => {
    const next = m.id === fallback?.model_id ? " It is the default, so another installed model takes its place." : "";
    const space = m.weights_bytes ? ` This frees up to ${(m.weights_bytes / 1e9).toFixed(1)} GB.` : "";
    if (window.confirm(`Delete ${m.model_ref} from this computer?${space}${next} Other programs that use Ollama lose it too.`))
      void action.run(() => api(`/models/${m.id}`, "DELETE"));
  };
  const latest = (id: string) => evaluations.data?.find((e) => e.model_id === id && e.score !== null);
  const edited = data?.models.find((m) => m.id === editing);
  const better = data?.recommendation && data.recommendation.model_id !== fallback?.model_id ? data.recommendation : null;
  return (
    <div className="stack wide">
      <div className="row spread">
        <div className="stack">
          <h1>Neural Core</h1>
          <p className="muted prose">Choose the models behind the agents by how they perform on this machine. Results come from executed code, not from another model&apos;s opinion.</p>
        </div>
        <div className="row">
          <a className="button primary" href="#library">Get more models</a>
          <a className="button" href="#cloud">Add cloud models</a>
          <button className="button" disabled={action.busy} onClick={() => action.run(() => api("/models/refresh", "POST"))}>Find installed models</button>
        </div>
      </div>
      <ErrorNote>{error ?? action.error}</ErrorNote>
      {data && Object.entries(data.provider_errors).map(([p, e]) => <ErrorNote key={p}>{e}</ErrorNote>)}
      {fallback?.provisional && !better && (
        <div className="notice" data-tone="warn">
          <strong>{names.get(fallback.model_id)}</strong> is the default for now.{" "}
          {latest(fallback.model_id)
            ? `It scored ${Math.round(latest(fallback.model_id)!.score! * 100)}% on this machine. Benchmark other models to compare, then choose one.`
            : fallback.reason}
        </div>
      )}
      {better && (
        <div className="notice row spread" data-tone="good">
          <span><strong>{better.model_ref}</strong> has the best measured score, {Math.round(better.score * 100)}%.</span>
          <button className="button primary" onClick={() => action.run(() => api("/models/roles/default", "PUT", { model_id: better.model_id }))}>Make it the default</button>
        </div>
      )}
      <Section title="Available models">
        {data?.models.length === 0 && <Empty>No models yet. Download one below, or connect a cloud provider.</Empty>}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Model</th><th>Size</th><th>Memory</th><th className="right">Context</th><th className="right">Score</th><th className="right">Speed</th><th>Actions</th></tr></thead>
            <tbody>
              {data?.models.filter((m) => m.installed).map((m) => {
                const score = latest(m.id);
                const isDefault = m.id === fallback?.model_id;
                return (
                  <tr key={m.id}>
                    <td>
                      <strong>{m.model_ref}</strong>
                      <div className="muted small">
                        {[isDefault && "default", m.loaded && "loaded", m.use_skills && "with skills", !m.supports_tools && "no tool support"].filter(Boolean).join(", ")}
                      </div>
                    </td>
                    <td className="small">{m.cloud ?? `${m.parameter_size ?? ""} ${m.quantization ?? ""}`}</td>
                    <td title={m.fit.message}><Status {...PLACEMENT[m.fit.placement]!} /></td>
                    <td className="right num">{m.context_length.toLocaleString()}</td>
                    <td className="right num">{score ? `${Math.round(score.score! * 100)}%` : <span className="muted">not measured</span>}</td>
                    <td className="right num">{score?.tokens_per_second ? `${score.tokens_per_second.toFixed(0)}/s` : ""}</td>
                    <td>
                      <div className="row small">
                        <button className="link" disabled={running || action.busy} onClick={() => benchmark(m)}>Benchmark</button>
                        <button className="link" onClick={() => setEditing(editing === m.id ? null : m.id)}>Settings</button>
                        {!isDefault && m.supports_tools && (
                          <button className="link" onClick={() => action.run(() => api("/models/roles/default", "PUT", { model_id: m.id }))}>Make default</button>
                        )}
                        {m.loaded && <button className="link" onClick={() => action.run(() => api(`/models/${m.id}/unload`, "POST"))}>Unload</button>}
                        {m.provider === "ollama" && <button className="link" disabled={action.busy} onClick={() => remove(m)}>Delete</button>}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {edited && <Settings key={edited.id} model={edited} onSaved={() => { setEditing(null); reload(); }} />}
      </Section>
      <ModelLibrary installed={data?.models.filter((m) => m.installed).length ?? 0} onChanged={reload} />
      <CloudModels onChanged={reload} />
      <Section
        title="Benchmark results"
        aside={running && <button className="button danger" onClick={() => action.run(() => api("/models/evaluations/cancel", "POST"))}>Stop benchmark</button>}
      >
        {evaluations.data?.length === 0 && <Empty>Nothing measured yet. A benchmark takes a few minutes and uses the GPU.</Empty>}
        {evaluations.data && evaluations.data.length > 0 && (
          <ul className="list">
            {evaluations.data.map((e) => <Result key={e.id} evaluation={e} name={names.get(e.model_id) ?? "Removed model"} />)}
          </ul>
        )}
      </Section>
    </div>
  );
}
