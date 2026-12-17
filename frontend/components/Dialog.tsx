"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "@/components/icons";

/** A pop-up over the page. Its content closes it through `close`. */
export function Dialog({ title, onClose, wide, children }: {
  title: string; wide?: boolean; onClose: () => void; children: (close: () => void) => ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => dialog.current?.close();
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
    dialog.current?.querySelector("input")?.focus(); // otherwise the button to close it has the focus
  }, []);
  return (
    <dialog ref={dialog} className={wide ? "dialog wide" : "dialog"} aria-labelledby="dialog-title" onClose={onClose}>
      <div className="row spread">
        <h2 id="dialog-title">{title}</h2>
        <button type="button" className="icon-button" aria-label="Close" onClick={close}><Icon name="close" /></button>
      </div>
      {children(close)}
    </dialog>
  );
}
