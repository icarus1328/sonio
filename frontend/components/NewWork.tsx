"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import type { GitHubRepository, GitHubStatus, Project, RequirementMessage } from "@/lib/types";
import { Icon } from "./icons";
import { ErrorNote } from "./ui";

type Source = { location: string; folder: string };
const EMPTY: Source = { location: "", folder: "" };
const MAX_SOURCES = 8;
const EXAMPLES = ["backend", "frontend", "database"];
const LANGUAGES = { "": "Decide from the request", python: "Python", javascript: "JavaScript", typescript: "TypeScript" };

/** One project can consist of several repositories. Each one becomes a folder of the project. */
function Repositories({ sources, onChange }: { sources: Source[]; onChange: (sources: Source[]) => void }) {
  const several = sources.length > 1;
  const account = useApi<GitHubStatus>("/github").data?.account;
  const { data: own, error: unlisted } = useApi<GitHubRepository[]>(account ? "/github/repositories" : null);
  const change = (index: number, part: Partial<Source>) => onChange(sources.map((s, i) => (i === index ? { ...s, ...part } : s)));
  return (
    <fieldset className="repositories">
      <legend>{several ? "Repositories" : "Repository"}</legend>
      <ol>
        {sources.map((s, i) => (
          <li key={i} data-several={several}>
            <label className="field">
              <span>GitHub link or folder</span>
              <input
                required
                placeholder="https://github.com/owner/repository"
                value={s.location}
                list={own ? "own-repositories" : undefined}
                spellCheck={false}
                onChange={(e) => change(i, { location: e.target.value })}
              />
            </label>
            {several && (
              <>
                <label className="field">
                  <span>Folder in the project</span>
                  <input
                    placeholder={EXAMPLES[i] ?? "its name"}
                    maxLength={40}
                    pattern="[A-Za-z0-9][A-Za-z0-9_\-]*"
                    title="Letters, digits, - and _"
                    value={s.folder}
                    spellCheck={false}
                    onChange={(e) => change(i, { folder: e.target.value })}
                  />
                </label>
                <button type="button" className="icon-button" aria-label={`Remove repository ${i + 1}`} onClick={() => onChange(sources.filter((_, n) => n !== i))}>
                  <Icon name="close" />
                </button>
              </>
            )}
          </li>
        ))}
      </ol>
      {own && (
        <datalist id="own-repositories">
          {own.map((r) => <option key={r.url} value={r.url}>{r.private ? `${r.name} (private)` : r.name}</option>)}
        </datalist>
      )}
      {sources.length < MAX_SOURCES && (
        <button type="button" className="icon-button add" onClick={() => onChange([...sources, EMPTY])}>
          <Icon name="plus" /> Add another repository
        </button>
      )}
      <p className="muted small">
        {several && "Without a folder name, the name of the repository is used. "}
        Sonio works on a copy and never changes the originals. Agents write and test Python, JavaScript and TypeScript. They can read repositories in other languages, but not change them.
      </p>
      <p className="muted small">
        {account ? (
          <>{`Type to search the repositories of ${account}.`}</>
        ) : (
          <>For private repositories, <Link className="link" href="/settings">connect GitHub</Link>.</>
        )}
      </p>
      <ErrorNote>{unlisted}</ErrorNote>
    </fieldset>
  );
}

export function NewWork() {
  const router = useRouter();
  const { busy, error, run } = useAction();
  const [origin, setOrigin] = useState<"new" | "imported">("new");
  const [name, setName] = useState("");
  const [request, setRequest] = useState("");
  const [sources, setSources] = useState<Source[]>([EMPTY]);
  const [approve, setApprove] = useState(false);
  const [team, setTeam] = useState(false);
  const [language, setLanguage] = useState<keyof typeof LANGUAGES>("");

  // A requirement from the generator fills the form. Starting stays the developer's decision.
  const requirement = useSearchParams().get("requirement");
  const form = useRef<HTMLFormElement>(null);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => {
    if (!requirement) return;
    let active = true;
    api<RequirementMessage>(`/requirements/messages/${encodeURIComponent(requirement)}`).then(
      (m) => {
        if (!active) return;
        setRequest(m.text);
        setName((old) => old || (m.document?.title ?? ""));
        form.current?.scrollIntoView({ block: "start" });
      },
      (e: Error) => active && setNotice(e.message),
    );
    return () => {
      active = false;
    };
  }, [requirement]);

  const start = () =>
    run(async () => {
      const project = await api<Project>("/projects", "POST", {
        name,
        objective: request,
        // With a single repository its content is the project itself, so there is no folder to name.
        sources: origin === "imported" ? sources.map((s) => ({ ...s, folder: sources.length > 1 ? s.folder : "" })) : [],
        language: (origin === "new" && language) || null,
      });
      try {
        if (approve || team) {
          await api(`/projects/${project.id}/settings`, "PATCH", { require_plan_approval: approve, team });
        }
        await api(`/projects/${project.id}/workflows`, "POST", { request });
      } finally {
        router.push(`/projects/${project.id}`); // the project exists even if the work could not start
      }
    });

  return (
    <form
      ref={form}
      className="panel stack"
      onSubmit={(e) => {
        e.preventDefault();
        void start();
      }}
    >
      <fieldset className="choice" aria-label="Project type">
        <label>
          <input type="radio" name="origin" checked={origin === "new"} onChange={() => setOrigin("new")} />
          New project
        </label>
        <label>
          <input type="radio" name="origin" checked={origin === "imported"} onChange={() => setOrigin("imported")} />
          Existing repositories
        </label>
      </fieldset>
      <label className="field">
        <span>Project name</span>
        <input required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      {origin === "imported" && <Repositories sources={sources} onChange={setSources} />}
      <label className="field">
        <span>{origin === "new" ? "What should be built?" : "What should change?"}</span>
        <textarea
          required
          minLength={10}
          maxLength={20000}
          value={request}
          onChange={(e) => setRequest(e.target.value)}
          placeholder="Describe the behaviour you need, including what should happen when things go wrong."
        />
      </label>
      {origin === "new" && (
        <label className="field">
          <span>Language</span>
          <select value={language} onChange={(e) => setLanguage(e.target.value as keyof typeof LANGUAGES)}>
            {Object.entries(LANGUAGES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      )}
      <div className="row spread">
        <div className="stack" style={{ gap: 6 }}>
          <label className="row small">
            <input type="checkbox" checked={approve} onChange={(e) => setApprove(e.target.checked)} />
            Ask me to approve the plan before coding
          </label>
          <label className="row small">
            <input type="checkbox" checked={team} onChange={(e) => setTeam(e.target.checked)} />
            Use the whole team, also for small work
          </label>
        </div>
        <button className="button primary" disabled={busy}>
          {!busy ? "Start work" : origin === "imported" ? "Copying the code" : "Starting"}
        </button>
      </div>
      <ErrorNote>{error ?? notice}</ErrorNote>
    </form>
  );
}
