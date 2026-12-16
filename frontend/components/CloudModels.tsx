"use client";

import { useEffect, useState } from "react";
import { Dialog } from "@/components/Dialog";
import { Icon } from "@/components/icons";
import { ErrorNote, Section, Status } from "@/components/ui";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { CloudModel, CloudProvider } from "@/lib/types";

const path = (p: CloudProvider) => `/models/cloud/${p.id}`;

function KeyForm({ provider, onAccepted }: { provider: CloudProvider; onAccepted: (offered: CloudModel[]) => void }) {
  const [key, setKey] = useState("");
  const [url, setUrl] = useState(provider.url);
  const { busy, error, run } = useAction();
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault();
        void run(async () => onAccepted(await api<CloudModel[]>(path(provider), "PUT", { key, url })));
      }}
    >
      {provider.needs_url && (
        <label className="field">
          <span>Address</span>
          <input type="url" required autoFocus value={url} placeholder="https://example.com/v1" onChange={(e) => setUrl(e.target.value)} />
        </label>
      )}
      <label className="field">
        <span>{provider.needs_url ? "API key, if it needs one" : "API key"}</span>
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          autoFocus={!provider.needs_url}
          required={!provider.needs_url}
          value={key}
          onChange={(e) => setKey(e.target.value)}
        />
      </label>
      {provider.key_page && (
        <p className="small">
          <a href={provider.key_page} target="_blank" rel="noreferrer">Get a key from {provider.name}</a>
        </p>
      )}
      <div className="notice small" data-tone="warn">
        Agents that use these models send your requests, project code, documents and test output to {provider.needs_url ? "this service" : provider.name},
        which may charge your account. Nothing is sent until you choose one of its models.
      </div>
      <p className="muted small">The key is encrypted for your Windows account and stays on this computer. It is only sent to {provider.needs_url ? "this address" : provider.name}.</p>
      <ErrorNote>{error}</ErrorNote>
      <div className="row">
        <button className="button primary" disabled={busy}>{busy ? "Checking the key" : "Check and save"}</button>
      </div>
    </form>
  );
}

function Picker({ provider, offered, onSaved }: { provider: CloudProvider; offered: CloudModel[]; onSaved: () => void }) {
  const [chosen, setChosen] = useState(() => new Set(offered.filter((m) => m.chosen).map((m) => m.ref)));
  const [search, setSearch] = useState("");
  const { busy, error, run } = useAction(onSaved);
  const listed = new Set(offered.map((m) => m.ref));
  const typed = [...chosen].filter((ref) => !listed.has(ref)).map((ref) => ({ ref, chosen: true, tools: true, max_context: null }));
  const term = search.trim();
  const shown = [...typed, ...offered].filter((m) => m.ref.toLowerCase().includes(term.toLowerCase()));
  const toggle = (ref: string) =>
    setChosen((now) => {
      const next = new Set(now);
      if (!next.delete(ref)) next.add(ref);
      return next;
    });
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault();
        void run(() => api(`${path(provider)}/models`, "PUT", { models: [...chosen] }));
      }}
    >
      <label className="field">
        <span>Find a model</span>
        <input type="search" autoFocus value={search} onChange={(e) => setSearch(e.target.value)} />
      </label>
      <ul className="picker" aria-label="Models">
        {shown.map((m) => (
          <li key={m.ref}>
            <label>
              <input type="checkbox" checked={chosen.has(m.ref)} disabled={!m.tools && !chosen.has(m.ref)} onChange={() => toggle(m.ref)} />
              <span>{m.ref}</span>
              <span className="muted small num">{m.tools ? m.max_context && `${m.max_context.toLocaleString()} tokens` : "no tool support"}</span>
            </label>
          </li>
        ))}
        {shown.length === 0 && (
          <li className="stack">
            <span className="muted">{term ? "Not in the list of this provider." : "This provider does not list its models. Type the name of one."}</span>
            {term && !/\s/.test(term) && (
              <button type="button" className="button" onClick={() => { toggle(term); setSearch(""); }}>Add {term} anyway</button>
            )}
          </li>
        )}
      </ul>
      <ErrorNote>{error}</ErrorNote>
      <div className="row">
        <button className="button primary" disabled={busy || (chosen.size === 0 && provider.chosen === 0)}>
          {chosen.size === 0 ? "Save" : `Use ${chosen.size} ${chosen.size === 1 ? "model" : "models"}`}
        </button>
        <span className="muted small">Then make one the default, or give it to single agents in Taskforce.</span>
      </div>
    </form>
  );
}

function Connection({ provider, onClose, onChanged }: { provider: CloudProvider; onClose: () => void; onChanged: () => void }) {
  const [offered, setOffered] = useState<CloudModel[] | null>(null);
  const [entering, setEntering] = useState(!provider.connected);
  const [removing, setRemoving] = useState(false);
  const { busy, error, run } = useAction();
  useEffect(() => {
    if (provider.connected) void run(async () => setOffered(await api<CloudModel[]>(`${path(provider)}/models`)));
    // Only when it opens: after a new key the answer already contains the models.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <Dialog
      title={entering ? `Connect ${provider.needs_url ? "another service" : provider.name}` : `Models from ${provider.needs_url ? "this service" : provider.name}`}
      onClose={onClose}
    >
      {(close) => entering ? (
        <KeyForm
          provider={provider}
          onAccepted={(models) => {
            setOffered(models);
            setEntering(false);
            onChanged();
          }}
        />
      ) : (
        <>
          {offered && <Picker provider={provider} offered={offered} onSaved={() => { onChanged(); close(); }} />}
          {!offered && !error && <p className="muted">Asking {provider.needs_url ? "the service" : provider.name} for its models</p>}
          <ErrorNote>{error}</ErrorNote>
          <div className="row small foot">
            <span className="muted wrap">{provider.needs_url ? provider.url : `Key saved ${provider.key_hint}`}</span>
            <button className="link" onClick={() => setEntering(true)}>{provider.needs_url ? "Change" : "Replace key"}</button>
            {removing ? (
              <button
                className="button danger"
                disabled={busy}
                onClick={() => run(async () => { await api(path(provider), "DELETE"); onChanged(); close(); })}
              >
                Delete the key and its models
              </button>
            ) : (
              <button className="link" onClick={() => setRemoving(true)}>Remove</button>
            )}
          </div>
        </>
      )}
    </Dialog>
  );
}

export function CloudModels({ onChanged }: { onChanged: () => void }) {
  const { data, error, reload } = useApi<CloudProvider[]>("/models/cloud");
  const [open, setOpen] = useState<string | null>(null);
  const provider = data?.find((p) => p.id === open);
  return (
    <div id="cloud">
      <Section title="Cloud models">
        <p className="muted prose">Optional. With an API key, agents can also use models that run at a provider. Models on this computer stay the default until you change it.</p>
        <ErrorNote>{error}</ErrorNote>
        <ul className="providers">
          {data?.map((p) => (
            <li key={p.id}>
              <button onClick={() => setOpen(p.id)}>
                <strong>{p.name}</strong>
                <span className="muted small">{p.models}</span>
                {p.problem ? (
                  <Status value="failed" label="Needs attention" />
                ) : p.connected ? (
                  <Status value="passed" label={p.chosen ? `${p.chosen} in use` : "Connected, none chosen"} />
                ) : (
                  <span className="add small"><Icon name="plus" />{p.needs_url ? "Add address" : "Add key"}</span>
                )}
              </button>
            </li>
          ))}
        </ul>
        {data?.filter((p) => p.problem).map((p) => <ErrorNote key={p.id}>{p.problem}</ErrorNote>)}
        {provider && (
          <Connection key={provider.id} provider={provider} onClose={() => setOpen(null)} onChanged={() => { reload(); onChanged(); }} />
        )}
      </Section>
    </div>
  );
}
