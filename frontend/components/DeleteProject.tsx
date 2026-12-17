"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import type { Project } from "@/lib/types";
import { Dialog } from "./Dialog";
import { Icon } from "./icons";
import { ErrorNote } from "./ui";

const FINISHED = ["COMPLETED", "FAILED", "CANCELLED"];

/** Deleting cannot be undone, so it takes a second step that says what is lost. */
export function DeleteProject({ project, onDone }: { project: Project; onDone: () => void }) {
  const [open, setOpen] = useState(false);
  const { busy, error, run } = useAction();
  const active = project.latest_workflow && !FINISHED.includes(project.latest_workflow.status);
  return (
    <>
      <button type="button" className="icon-button" aria-label={`Delete ${project.name}`} title="Delete" onClick={() => setOpen(true)}>
        <Icon name="trash" />
      </button>
      {open && (
        <Dialog title={`Delete ${project.name}?`} onClose={() => setOpen(false)}>
          {(close) => (
            <>
              {active ? (
                <p>Something is still being built in this project. Open it and cancel the work first.</p>
              ) : (
                <p>
                  This deletes the project folder with all code and its Git history, and the plans, tests and reports of all work in it. It cannot be undone.
                  {project.origin === "imported" && " The repositories it was copied from are not touched."}
                </p>
              )}
              <ErrorNote>{error}</ErrorNote>
              <div className="row">
                <button type="button" className="button" onClick={close}>{active ? "Close" : "Keep it"}</button>
                {!active && (
                  <button
                    type="button"
                    className="button danger"
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        await api(`/projects/${project.id}`, "DELETE");
                        close();
                        onDone();
                      })
                    }
                  >
                    {busy ? "Deleting" : "Delete for good"}
                  </button>
                )}
              </div>
            </>
          )}
        </Dialog>
      )}
    </>
  );
}
