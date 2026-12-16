import type { ReactNode } from "react";
import { tone, words } from "@/lib/format";

export function Status({ value, label }: { value: string; label?: string }) {
  return (
    <span className="status" data-tone={tone(value)}>
      {label ?? words(value)}
    </span>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  return children ? (
    <div className="notice" data-tone="bad" role="alert">
      {children}
    </div>
  ) : null;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="muted panel">{children}</p>;
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="stack">
      <div className="row spread">
        <h2>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}
