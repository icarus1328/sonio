"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { useAction, useApi } from "@/lib/hooks";
import { Dialog } from "./Dialog";
import { Icon } from "./icons";
import { ErrorNote } from "./ui";

/** `first`: the play button starts it. These are all that belong together, such as a server and its pages. */
interface Program { title: string; web: boolean; first: boolean }
interface RunState {
  state: "preparing" | "waiting" | "running" | "ended";
  output: string;
  length: number;
  exit_code: number | null;
  outcome: string | null;
  address: string | null;
}

function progress(s: RunState | null): string {
  if (!s) return "Starting";
  if (s.state === "preparing") return "Copying the project";
  if (s.state === "waiting") return "Waiting until other code has finished";
  if (s.state === "running") return "Running";
  if (s.outcome === "cancelled") return "Stopped";
  if (s.outcome === "timed_out") return "Stopped after four hours";
  if (s.outcome === "failed") return "Could not start";
  return s.exit_code === 0 ? "Finished" : `Ended with an error, exit code ${s.exit_code}`;
}

interface PanelProps {
  path: string;
  program: Program;
  alone: boolean; // no other program starts together with it
  shown: boolean;
  onState: (title: string, text: string, address: string | null) => void;
}

/** One program. It stays while another one is shown, so that nothing it prints is missed. */
function Panel({ path, program, alone, shown, onState }: PanelProps) {
  const { title, web, first } = program;
  const [args, setArgs] = useState("");
  const [line, setLine] = useState("");
  const [screen, setScreen] = useState("");
  const [state, setState] = useState<RunState | null>(null);
  const [round, setRound] = useState(0); // every start is a new round
  const [following, setFollowing] = useState(false);
  const { busy, error, run } = useAction();
  const output = useRef<HTMLPreElement>(null);
  const active = following && state?.state !== "ended";
  const status = round ? progress(state) : "Not started";
  const address = active ? (state?.address ?? null) : null;
  useEffect(() => onState(title, status, address), [onState, title, status, address]);

  const start = (given: string) =>
    run(async () => {
      await api(path, "POST", { program: title, arguments: given });
      setScreen((old) => `${old && `${old.trimEnd()}\n\n`}> ${title} ${given}`.trimEnd() + "\n");
      setState(null);
      setFollowing(true);
      setRound((n) => n + 1);
    });

  // The button that opened this window was already the wish to start. A program that needs arguments explains them.
  const begun = useRef<"no" | "yes" | "explained">("no");
  const refused = round === 1 && state?.state === "ended" && state.outcome === "exited" && state.exit_code !== 0;
  useEffect(() => {
    if (!first) return;
    if (begun.current === "no") {
      begun.current = "yes";
      void start("");
    } else if (begun.current === "yes" && refused && alone && !web) {
      begun.current = "explained";
      void start("--help");
    }
  });

  useEffect(() => {
    if (!round) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    let seen = 0;
    const look = async () => {
      let next: RunState | null = null;
      try {
        next = await api<RunState>(`${path}?program=${encodeURIComponent(title)}&since=${seen}`);
      } catch {
        // the backend may be restarting; the next look shows it
      }
      if (!current) return;
      if (next) {
        const news = next.output;
        seen = next.length;
        if (news) setScreen((old) => old + news);
        setState(next);
      }
      // Slower afterwards, only so that what the program saved is kept while the window is open.
      timer = setTimeout(look, next?.state === "ended" ? 30_000 : 400);
    };
    void look();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [path, title, round]);

  useEffect(() => {
    output.current?.scrollTo?.(0, output.current.scrollHeight);
  }, [screen, shown]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void start(args);
  };
  const send = (e: FormEvent) => {
    e.preventDefault();
    const text = line;
    setLine("");
    void run(() => api(`${path}/input`, "POST", { program: title, text }));
  };
  return (
    <div className="stack" hidden={!shown}>
      <form onSubmit={submit}>
        <div className="row run-line">
          {!web && (
            <label className="field">
              <span>Arguments for {title}</span>
              <input value={args} disabled={active} onChange={(e) => setArgs(e.target.value)} placeholder="For example --help" spellCheck={false} autoComplete="off" />
            </label>
          )}
          {active ? (
            <button type="button" className="button icon danger" aria-label="Stop" title="Stop" onClick={() => void run(() => api(`${path}/stop`, "POST", { program: title }))}>
              <Icon name="stop" />
            </button>
          ) : (
            <button className="button icon primary" aria-label="Start" title="Start" disabled={busy}><Icon name="play" /></button>
          )}
        </div>
      </form>
      <div className="row spread">
        <span className="muted small" role="status">{status}</span>
        {address && (
          <a className="button primary" href={address} target="_blank" rel="noreferrer">Open in the browser</a>
        )}
      </div>
      <pre ref={output} className="screen" tabIndex={0} aria-label="Output">{screen}</pre>
      {active && state?.state === "running" && !web && (
        <form className="row run-line" onSubmit={send}>
          <label className="field">
            <span>Type to the program</span>
            <input value={line} onChange={(e) => setLine(e.target.value)} spellCheck={false} autoComplete="off" />
          </label>
          <button className="button">Send</button>
        </form>
      )}
      <ErrorNote>{error}</ErrorNote>
    </div>
  );
}

function Window({ projectId, programs }: { projectId: string; programs: Program[] }) {
  const together = programs.filter((p) => p.first);
  const [chosen, setChosen] = useState((together[0] ?? programs[0])?.title);
  const [states, setStates] = useState<Record<string, { text: string; address: string | null }>>({});
  const onState = useCallback((title: string, text: string, address: string | null) => {
    setStates((old) => ({ ...old, [title]: { text, address } }));
  }, []);
  return (
    <>
      {programs.length > 1 && (
        <ul className="programs" aria-label="Programs">
          {programs.map(({ title }) => (
            <li key={title}>
              <button type="button" aria-pressed={title === chosen} onClick={() => setChosen(title)}>
                <span>{title}</span>
                <span className="muted small">{states[title]?.text}</span>
              </button>
              {states[title]?.address && (
                <a href={states[title].address} target="_blank" rel="noreferrer" aria-label={`Open ${title}`}>Open</a>
              )}
            </li>
          ))}
        </ul>
      )}
      {programs.map((p) => (
        <Panel key={p.title} path={`/projects/${projectId}/run`} program={p} alone={together.length < 2} shown={p.title === chosen} onState={onState} />
      ))}
      <p className="muted small">Programs work on a copy. Files they save stay until you close this window, and the project does not change.</p>
    </>
  );
}

function Loader({ projectId }: { projectId: string }) {
  const programs = useApi<Program[]>(`/projects/${projectId}/run/programs`);
  if (programs.error) return <ErrorNote>{programs.error}</ErrorNote>;
  if (!programs.data) return <p className="muted">Looking for programs</p>;
  if (!programs.data.length) return <p>Nothing here can be started by itself. The project only contains code that other programs use.</p>;
  return <Window projectId={projectId} programs={programs.data} />;
}

/** Lets the developer use what was built, before deciding whether to merge it. */
export function RunProgram({ projectId, projectName }: { projectId: string; projectName: string }) {
  const [open, setOpen] = useState(false);
  const close = () => {
    setOpen(false);
    void api(`/projects/${projectId}/run`, "DELETE").catch(() => undefined); // it also ends without this, later
  };
  return (
    <>
      <button type="button" className="button icon" aria-label="Run the program" title="Run the program" onClick={() => setOpen(true)}>
        <Icon name="play" />
      </button>
      {open && <Dialog title={projectName} wide onClose={close}>{() => <Loader projectId={projectId} />}</Dialog>}
    </>
  );
}
