import type { RequirementDocument } from "@/lib/types";

function Items({ title, items, prefix }: { title: string; items: string[]; prefix?: string }) {
  if (items.length === 0) return null;
  return (
    <section>
      <h3>{title}</h3>
      <ul>
        {items.map((item, i) => (
          <li key={i}>
            {prefix && <span className="muted num">{`${prefix}-${String(i + 1).padStart(3, "0")} `}</span>}
            {item}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** A generated requirement. It shows the same content as its Markdown text, which is what gets copied and sent. */
export function Requirement({ document: d }: { document: RequirementDocument }) {
  return (
    <div className="requirement">
      <h2>{d.title}</h2>
      <p>{d.overview}</p>
      <section>
        <h3>User stories</h3>
        {d.stories.map((s, i) => (
          <div key={i} className="story">
            <h4>
              {i + 1}. {s.title} <span className="muted">{s.priority}</span>
            </h4>
            <p>{s.journey}</p>
            <ul>
              {s.scenarios.map((c, n) => (
                <li key={n}>
                  Given {c.given}, when {c.when}, then {c.then}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>
      <Items title="Edge cases" items={d.edge_cases} />
      <Items title="Functional requirements" items={d.requirements} prefix="FR" />
      <Items title="Key entities" items={d.entities.map((e) => `${e.name}: ${e.description}`)} />
      <Items title="Success criteria" items={d.success} prefix="SC" />
      <Items title="Assumptions" items={[...d.assumptions, ...d.questions.map((q) => q.assumed)]} />
    </div>
  );
}
