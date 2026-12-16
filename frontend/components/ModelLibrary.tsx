"use client";

import { useEffect, useRef, useState } from "react";
import { Dialog } from "@/components/Dialog";
import { Icon } from "@/components/icons";
import { Empty, ErrorNote, Section, Status } from "@/components/ui";
import { api } from "@/lib/api";
import { gb } from "@/lib/format";
import { useAction, useApi } from "@/lib/hooks";
import type { Download, Library, LibraryModel, LibraryVariant } from "@/lib/types";

const PAGE = 12;
const RUNS: Record<string, { value: string; label: string }> = {
  gpu: { value: "passed", label: "Runs well" },
  partial: { value: "pending", label: "Runs slowly" },
  cpu: { value: "pending", label: "Runs slowly" },
  too_large: { value: "failed", label: "Too large" },
  unknown: { value: "none", label: "Unknown" },
};
const size = (bytes: number) => (bytes < 1e9 ? `${Math.round(bytes / 1e6)} MB` : `${(bytes / 1e9).toFixed(1)} GB`);
const active = (d: Download) => d.status === "queued" || d.status === "downloading";

/** The best that any size of a model does on this computer. */
function best(model: LibraryModel): string {
  const all = model.sizes.map((s) => s.placement);
  return ["gpu", "partial", "cpu", "unknown"].find((p) => all.includes(p)) ?? "too_large";
}

function Downloads({ items, onChanged }: { items: Download[]; onChanged: () => void }) {
  const { error, run } = useAction(onChanged);
  if (items.length === 0) return null;
  return (
    <div className="panel stack" role="region" aria-label="Downloads">
      {items.map((d) => (
        <div key={d.ref} className="download">
          <strong className="wrap">{d.ref}</strong>
          {active(d) ? (
            <span className="muted small num">
              {d.status === "queued" ? "Waiting" : d.detail && d.done === 0 ? "Starting" : d.detail && d.done >= d.total ? "Checking the files" : `${size(d.done)} of ${size(d.total)}`}
            </span>
          ) : (
            <Status value={d.status === "finished" ? "passed" : d.status === "failed" ? "failed" : "none"} label={d.status === "finished" ? "Installed" : d.status === "failed" ? "Failed" : "Cancelled"} />
          )}
          <button className="link small" onClick={() => run(() => api(`/models/downloads/${d.ref}`, "DELETE"))}>{active(d) ? "Cancel" : "Dismiss"}</button>
          {active(d) && <progress max={d.total} value={d.done} aria-label={`Download of ${d.ref}`} />}
          {d.status === "failed" && <p className="small">{d.detail}</p>}
          {d.status === "cancelled" && <p className="muted small">If you download it again, it continues where it stopped.</p>}
        </div>
      ))}
      <ErrorNote>{error}</ErrorNote>
    </div>
  );
}

function Variants({ model, busyWith, canDownload, onStarted, close }: {
  model: LibraryModel; busyWith: Set<string>; canDownload: boolean; onStarted: () => void; close: () => void;
}) {
  const { data, error } = useApi<LibraryVariant[]>(`/models/library/${model.name}`);
  const [all, setAll] = useState(false);
  const { busy, error: failed, run } = useAction(() => { onStarted(); close(); });
  const main = data?.filter((v) => v.main || v.installed) ?? [];
  const shown = all || main.length === 0 ? data : main;
  return (
    <>
      <p className="muted">{model.description}</p>
      {!model.abilities.includes("tools") && (
        <div className="notice small" data-tone="warn">This model cannot use tools, so agents cannot work with it. {model.abilities.includes("vision") && "It can still describe attached pictures."}</div>
      )}
      <ErrorNote>{error ?? failed}</ErrorNote>
      {!data && !error && <p className="muted">Asking ollama.com for the sizes</p>}
      <ul className="variants">
        {shown?.map((v) => (
          <li key={v.ref}>
            <div className="stack" style={{ gap: 2 }}>
              <strong className="wrap">{v.ref}</strong>
              <span className="muted small num">{[size(v.bytes), v.context && `${v.context} context`, v.inputs.includes("Image") && "reads images"].filter(Boolean).join(", ")}</span>
              <span title={v.fit.message}><Status {...(RUNS[v.fit.placement] ?? RUNS.unknown!)} /></span>
            </div>
            {v.installed && !v.outdated ? (
              <span className="muted small">Installed</span>
            ) : (
              <button
                className="button"
                disabled={busy || !canDownload || busyWith.has(v.ref)}
                onClick={() => {
                  const large = `${v.ref} is probably too large for this computer. ${v.fit.message} Download it anyway?`;
                  if (v.fit.placement !== "too_large" || window.confirm(large)) void run(() => api("/models/downloads", "POST", { model: v.ref }));
                }}
              >
                {busyWith.has(v.ref) ? "Downloading" : v.outdated ? "Update" : "Download"}
              </button>
            )}
          </li>
        ))}
      </ul>
      {data && !all && main.length > 0 && main.length < data.length && (
        <button className="link small" style={{ justifySelf: "start" }} onClick={() => setAll(true)}>Show all {data.length} versions, with other precision</button>
      )}
      <p className="muted small">
        Whether it runs is an estimate from the size and this computer&apos;s memory. <a href={`https://ollama.com/library/${model.name}`} target="_blank" rel="noreferrer">More about {model.name} and its license</a>
      </p>
    </>
  );
}

/** `installed` is the number of installed models; when it changes, the marks in the list are out of date. */
export function ModelLibrary({ installed, onChanged }: { installed: number; onChanged: () => void }) {
  const library = useApi<Library>("/models/library", installed);
  const [polling, setPolling] = useState(false);
  const downloads = useApi<Download[]>("/models/downloads", installed, polling ? 1000 : undefined);
  const refresh = useAction(library.reload);
  const [search, setSearch] = useState("");
  const [runs, setRuns] = useState(true);
  const [tools, setTools] = useState(true);
  const [order, setOrder] = useState("popular");
  const [count, setCount] = useState(PAGE);
  const [open, setOpen] = useState<string | null>(null);

  const working = new Set(downloads.data?.filter(active).map((d) => d.ref));
  const { reload } = library;
  const before = useRef(0);
  useEffect(() => {
    setPolling(working.size > 0);
    if (working.size < before.current) {
      onChanged();
      reload();
    }
    before.current = working.size;
  }, [working.size, onChanged, reload]);

  const machine = library.data?.machine;
  const term = search.trim().toLowerCase();
  const found = (library.data?.models ?? [])
    .filter((m) => `${m.name} ${m.description}`.toLowerCase().includes(term))
    .filter((m) => !tools || m.abilities.includes("tools"))
    .filter((m) => !runs || best(m) !== "too_large");
  if (order === "newest") found.sort((a, b) => (b.updated ?? "").localeCompare(a.updated ?? ""));
  const model = library.data?.models.find((m) => m.name === open);
  return (
    <div id="library">
      <Section
        title="Get more models"
        aside={
          <button className="button" disabled={refresh.busy} onClick={() => refresh.run(() => api("/models/library?fresh=true"))}>
            {refresh.busy ? "Checking" : "Check for new models"}
          </button>
        }
      >
        <p className="muted prose">
          Open models from ollama.com, always the current list. They run on this computer, free of charge.
          {machine && ` Yours has ${machine.gpu ? `${gb(machine.gpu_mb)} of GPU memory` : "no supported GPU"}, ${gb(machine.ram_mb)} of memory${machine.disk_free ? ` and ${Math.round(machine.disk_free / 1e9)} GB of free disk space` : ""}.`}
        </p>
        {library.data && !library.data.runtime.ok && (
          <div className="notice" data-tone="warn">
            Downloading needs Ollama, which does not run on this computer. <a href="https://ollama.com/download" target="_blank" rel="noreferrer">Install Ollama</a>, or start it.
          </div>
        )}
        <Downloads items={downloads.data ?? []} onChanged={downloads.reload} />
        <ErrorNote>{library.error ?? refresh.error}</ErrorNote>
        <div className="filters">
          <label className="field">
            <span>Find a model</span>
            <input type="search" value={search} placeholder="Name or purpose, such as code" onChange={(e) => { setSearch(e.target.value); setCount(PAGE); }} />
          </label>
          <label className="field">
            <span>Order</span>
            <select value={order} onChange={(e) => setOrder(e.target.value)}>
              <option value="popular">Most popular</option>
              <option value="newest">Newest</option>
            </select>
          </label>
          <label className="row small"><input type="checkbox" checked={runs} onChange={(e) => setRuns(e.target.checked)} />Runs on this computer</label>
          <label className="row small"><input type="checkbox" checked={tools} onChange={(e) => setTools(e.target.checked)} />Works with agents</label>
        </div>
        {!library.data && !library.error && <p className="muted">Asking ollama.com for its models</p>}
        {library.data && found.length === 0 && <Empty>No model matches. Remove a filter or search for something else.</Empty>}
        <ul className="providers models">
          {found.slice(0, count).map((m) => (
            <li key={m.name}>
              <button onClick={() => setOpen(m.name)}>
                <strong className="wrap">{m.name}</strong>
                <span className="muted small about">{m.description}</span>
                <span className="sizes small num">
                  {m.sizes.map((s) => <span key={s.label} data-placement={s.placement} title={(RUNS[s.placement] ?? RUNS.unknown!).label}>{s.label}</span>)}
                </span>
                <span className="row">
                  <Status {...(RUNS[best(m)] ?? RUNS.unknown!)} />
                  {m.installed && <span className="muted small">Installed</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
        {found.length > count && (
          <button className="button" style={{ justifySelf: "start" }} onClick={() => setCount(count + 2 * PAGE)}>Show more, {found.length - count} left</button>
        )}
      </Section>
      {model && (
        <Dialog title={model.name} onClose={() => setOpen(null)}>
          {(close) => (
            <Variants model={model} busyWith={working} canDownload={library.data!.runtime.ok} onStarted={downloads.reload} close={close} />
          )}
        </Dialog>
      )}
    </div>
  );
}
