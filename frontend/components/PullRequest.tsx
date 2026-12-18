"use client";

import Link from "next/link";
import { useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { PullRequestPreview } from "@/lib/types";
import { Dialog } from "./Dialog";
import { ErrorNote } from "./ui";

function Form({ path, shown, onDone }: { path: string; shown: PullRequestPreview; onDone: () => void }) {
  const [title, setTitle] = useState(shown.title ?? "");
  const [body, setBody] = useState(shown.body ?? "");
  const { busy, error, run } = useAction(onDone);
  const commits = shown.commits === 1 ? "1 commit" : `${shown.commits} commits`;
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault();
        void run(() => api(path, "POST", { title, body }));
      }}
    >
      <p className="prose">
        {`This publishes ${commits} as the branch ${shown.branch} in ${shown.repository}, and asks for it to be merged into ${shown.base}. `}
        {shown.account
          ? `It is done as ${shown.account}. Everybody who can see the repository can see it. ${shown.base} itself is not changed.`
          : null}
      </p>
      {!shown.account && <p>No GitHub account is connected. <Link className="link" href="/settings">Connect one in Protocols</Link>.</p>}
      <label className="field">
        <span>Title</span>
        <input required maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label className="field">
        <span>Description</span>
        <textarea maxLength={60000} value={body} onChange={(e) => setBody(e.target.value)} />
      </label>
      <ErrorNote>{error}</ErrorNote>
      <div className="row">
        <button className="button primary" disabled={busy || !shown.account}>{busy ? "Publishing" : "Publish the pull request"}</button>
      </div>
    </form>
  );
}

/** Offer finished work to the repository on GitHub that it came from. */
export function PullRequest({ workflowId, url, onDone }: { workflowId: string; url: string | null; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const path = `/workflows/${workflowId}/pull-request`;
  const { data, error } = useApi<PullRequestPreview>(open ? path : null);
  if (url) return <a className="button" href={url} target="_blank" rel="noreferrer">See the pull request</a>;
  return (
    <>
      <button className="button" onClick={() => setOpen(true)}>Open a pull request</button>
      {open && (
        <Dialog title="Open a pull request on GitHub" wide onClose={() => setOpen(false)}>
          {(close) => (
            <>
              <ErrorNote>{error}</ErrorNote>
              {!data && !error && <p className="muted">Loading</p>}
              {data && !data.possible && <p className="prose">{data.reason}</p>}
              {data?.possible && <Form path={path} shown={data} onDone={() => { close(); onDone(); }} />}
            </>
          )}
        </Dialog>
      )}
    </>
  );
}
