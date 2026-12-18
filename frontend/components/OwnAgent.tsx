"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import type { AgentDefinition } from "@/lib/types";
import { Dialog } from "./Dialog";
import { ErrorNote } from "./ui";

/** Make a copy of an agent, or change or delete a copy. */
export function OwnAgent({ agent, onDone }: { agent: AgentDefinition; onDone: () => void }) {
  const own = agent.base_role !== null;
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [extra, setExtra] = useState("");
  const { busy, error, run } = useAction(onDone);
  const job = agent.title.match(/\((.+)\)$/)?.[1] ?? agent.title;
  const show = () => {
    setName(own ? agent.title.replace(/ \(.+\)$/, "") : "");
    setExtra(agent.extra ?? "");
    setOpen(true);
  };
  const remove = () => {
    if (confirm(`Delete ${agent.title}? Tasks that were given to it go back to the usual agent.`)) {
      void run(() => api(`/agents/${agent.role}`, "DELETE"));
    }
  };
  return (
    <div className="row small">
      <button type="button" className="link" onClick={show} aria-label={own ? `Change ${agent.title}` : `Make a copy of ${agent.title}`}>
        {own ? "Change" : "Make a copy"}
      </button>
      {own && <button type="button" className="link" disabled={busy} onClick={remove} aria-label={`Delete ${agent.title}`}>Delete</button>}
      {!open && <ErrorNote>{error}</ErrorNote>}
      {open && (
        <Dialog title={own ? `Change ${agent.title}` : `Copy ${agent.title}`} onClose={() => setOpen(false)}>
          {(close) => (
            <form
              className="stack"
              onSubmit={(e) => {
                e.preventDefault();
                void run(async () => {
                  await (own
                    ? api(`/agents/${agent.role}`, "PUT", { name, extra })
                    : api("/agents", "POST", { base_role: agent.role, name, extra }));
                  close();
                });
              }}
            >
              <label className="field">
                <span>{`Name, shown as "${name.trim() || "Ada"} (${job})"`}</span>
                <input required maxLength={40} value={name} onChange={(e) => setName(e.target.value)} />
              </label>
              <label className="field">
                <span>What only this agent is told (optional)</span>
                <textarea maxLength={4000} value={extra} placeholder="Prefer simple solutions and short functions." onChange={(e) => setExtra(e.target.value)} />
              </label>
              <p className="muted small">It has the same tools and permissions as the original. Give it tasks in the Plan tab of a project.</p>
              <ErrorNote>{error}</ErrorNote>
              <div className="row"><button className="button primary" disabled={busy}>{own ? "Save" : "Make the copy"}</button></div>
            </form>
          )}
        </Dialog>
      )}
    </div>
  );
}
