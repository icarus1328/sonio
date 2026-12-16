"use client";

import { useState } from "react";
import { words } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import type { WorkflowDetail } from "@/lib/types";
import { Empty, ErrorNote, Section, Status } from "../ui";

interface DiffData {
  files: { path: string; change: string; added: number; removed: number }[];
  diff: string;
  truncated: boolean;
}

/** Split a git diff into the changed lines of each file. */
export function splitDiff(diff: string): Map<string, string[]> {
  const files = new Map<string, string[]>();
  for (const part of diff.split(/^diff --git /m).slice(1)) {
    const lines = part.split("\n");
    const path = /^a\/.* b\/(.*)$/.exec(lines[0] ?? "")?.[1];
    const start = lines.findIndex((l) => l.startsWith("@@"));
    if (path) files.set(path, start < 0 ? [] : lines.slice(start, lines.at(-1) === "" ? -1 : undefined));
  }
  return files;
}

const lineClass = (line: string) =>
  line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : undefined;

export function Changes({ workflow, version }: { workflow: WorkflowDetail; version: number }) {
  const { data, error } = useApi<DiffData>(`/workflows/${workflow.id}/diff`, version);
  const pieces = splitDiff(data?.diff ?? "");
  return (
    <div className="stack wide">
      <ErrorNote>{error}</ErrorNote>
      {workflow.findings.length > 0 && (
        <Section title="Review findings">
          <ul className="list">
            {workflow.findings.map((f) => (
              <li key={f.id}>
                <div className="row spread">
                  <span className="row">
                    <Status value={f.severity} />
                    <code>
                      {f.path}
                      {f.line ? `:${f.line}` : ""}
                    </code>
                  </span>
                  <span className="muted small">{`${f.source.replaceAll("_", " ")}, ${f.status}`}</span>
                </div>
                <p className="prose">{f.message}</p>
                {f.resolution && <p className="muted small prose">{`${words(f.status)}: ${f.resolution}`}</p>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      <Section title="Changed files" aside={workflow.branch && <code className="muted">{workflow.branch}</code>}>
        {data?.files.length === 0 && (
          <Empty>Nothing has been committed yet. Work is committed after each verified task.</Empty>
        )}
        {data?.files.map((f) => (
          <details key={f.path} className="diff" open={f.path.endsWith(".py") && !f.path.startsWith("tests/")}>
            <summary>
              <code>{f.path}</code> <span className="small muted num">{`${f.change}, +${f.added} -${f.removed}`}</span>
            </summary>
            <pre>
              {(pieces.get(f.path) ?? []).map((line, i) => (
                <span key={i} className={lineClass(line)}>
                  {line || " "}
                </span>
              ))}
            </pre>
          </details>
        ))}
        {data?.truncated && <p className="muted small">The diff is very large, so only the first part is shown.</p>}
      </Section>
    </div>
  );
}

export function Files({ projectId, version }: { projectId: string; version: number }) {
  const files = useApi<{ path: string; size: number }[]>(`/projects/${projectId}/files`, version);
  const [selected, setSelected] = useState<string | null>(null);
  const path = selected ?? files.data?.find((f) => f.path === "README.md")?.path ?? files.data?.[0]?.path ?? null;
  const content = useApi<{ content: string; binary: boolean; truncated: boolean }>(
    path ? `/projects/${projectId}/files/content?path=${encodeURIComponent(path)}` : null,
    version,
  );
  if (files.error) return <ErrorNote>{files.error}</ErrorNote>;
  if (files.data?.length === 0) return <Empty>This project has no files yet.</Empty>;
  return (
    <div className="files">
      <ul className="list" aria-label="Files">
        {files.data?.map((f) => (
          <li key={f.path}>
            <button
              className="mono clip"
              title={f.path}
              aria-current={f.path === path || undefined}
              onClick={() => setSelected(f.path)}
            >
              {f.path}
            </button>
          </li>
        ))}
      </ul>
      <div className="stack">
        {path && <code>{path}</code>}
        <ErrorNote>{content.error}</ErrorNote>
        {content.data?.binary && <Empty>This is a binary file.</Empty>}
        {content.data && !content.data.binary && <pre className="panel">{content.data.content || "(empty file)"}</pre>}
        {content.data?.truncated && <p className="muted small">Only the first part of this file is shown.</p>}
      </div>
    </div>
  );
}
