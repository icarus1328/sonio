import type { Project } from "@/lib/types";

type Settings = Project["settings"];
type Way = "parallel" | "sequence" | "main";
export const PARALLEL: Settings = { team: true, parallel: 3 };

const WAYS: Record<Way, string> = {
  parallel: "Several at the same time",
  sequence: "Several, one after another",
  main: "One main engineer, more for large work",
};

const HINTS: Record<Way, string> = {
  parallel: "Parts that do not need each other are written in parallel. In languages other than Python, JavaScript and TypeScript, one engineer works at a time.",
  sequence: "Each agent starts when the one before has finished.",
  main: "One agent writes, runs and fixes everything.",
};

const wayOf = (s: Settings): Way => ((s.parallel ?? 1) > 1 ? "parallel" : s.team ? "sequence" : "main");

/** How the agents of a project share the work. */
export function TeamChoice({ value, onChange }: { value: Settings; onChange: (value: Settings) => void }) {
  const way = wayOf(value);
  const choose = (next: Way) => onChange(next === "parallel" ? PARALLEL : { team: next === "sequence", parallel: 1 });
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="team-choice">
        <label className="field">
          <span>How the agents work</span>
          <select value={way} onChange={(e) => choose(e.target.value as Way)}>
            {Object.entries(WAYS).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
          </select>
        </label>
        {way === "parallel" && (
          <label className="field">
            <span>At most</span>
            <select value={value.parallel} onChange={(e) => onChange({ team: true, parallel: Number(e.target.value) })}>
              {[2, 3, 4].map((n) => <option key={n} value={n}>{`${n} agents`}</option>)}
            </select>
          </label>
        )}
      </div>
      <p className="muted small">{HINTS[way]}</p>
    </div>
  );
}
