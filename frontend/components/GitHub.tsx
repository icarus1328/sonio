"use client";

import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { GitHubStatus } from "@/lib/types";
import { ErrorNote, Section } from "./ui";

/** Connect a GitHub account, so that its private repositories can be used in projects. */
export function GitHub() {
  // A sign-in happens in another window, so its end is only seen by asking for it.
  const { data, error, reload } = useApi<GitHubStatus>("/github", 0, 3000);
  const { busy, error: failed, run } = useAction(reload);
  const choose = (account: string) => void run(() => api("/github", "PUT", { account }));
  const others = data?.accounts.filter((a) => a !== data.account) ?? [];
  return (
    <Section title="GitHub">
      <div className="stack">
        <p className="muted prose">
          {data?.account ? (
            <>Connected as <strong className="account">{data.account}</strong>. Its repositories can be chosen when you start new work.</>
          ) : (
            "Connect an account to choose from its repositories, including private ones. Public repositories work without it."
          )}
        </p>
        {data && !data.available && (
          <p className="muted prose">Git Credential Manager was not found. It is part of Git for Windows.</p>
        )}
        {data?.available && (
          <div className="row">
            {data.signing_in ? (
              <>
                <span role="status">Finish signing in on the page that opened in your browser.</span>
                <button className="button" disabled={busy} onClick={() => void run(() => api("/github/sign-in", "DELETE"))}>Cancel</button>
              </>
            ) : (
              <>
                {others.map((a) => (
                  <button key={a} className="button" disabled={busy} onClick={() => choose(a)}>{`Use ${a}`}</button>
                ))}
                <button
                  className={others.length || data.account ? "button" : "button primary"}
                  disabled={busy}
                  onClick={() => void run(() => api("/github/sign-in", "POST"))}
                >
                  {data.accounts.length ? "Sign in with another account" : "Connect GitHub"}
                </button>
                {data.account && (
                  <button className="button danger" disabled={busy} onClick={() => void run(() => api("/github", "DELETE"))}>Disconnect</button>
                )}
              </>
            )}
          </div>
        )}
        <p className="muted small prose">
          You sign in on GitHub&apos;s own page. Windows keeps the access, and Sonio only remembers the account name. Disconnecting makes Sonio forget it, but the account stays signed in for Git on this computer. Sonio reads repositories and never pushes to them. Code that agents run on this computer could reach a stored sign-in, so only import repositories you trust.
        </p>
        <ErrorNote>{failed ?? data?.error ?? error}</ErrorNote>
      </div>
    </Section>
  );
}
