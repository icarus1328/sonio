"use client";

import { useRouter } from "next/navigation";
import { type DragEvent, useEffect, useRef, useState } from "react";
import { Core } from "@/components/Core";
import { Icon } from "@/components/icons";
import { Requirement } from "@/components/Requirement";
import { ErrorNote } from "@/components/ui";
import { api, upload } from "@/lib/api";
import { day } from "@/lib/format";
import { useAction, useApi, useEvents } from "@/lib/hooks";
import type { RequirementChat, RequirementMessage } from "@/lib/types";

const MAX_FILES = 5;
const FILE_TYPES = ".pdf,.png,.jpg,.jpeg,.webp";

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    setTimeout(() => setState("idle"), 2000);
  };
  const label = { idle: "Copy", copied: "Copied", failed: "Could not copy" }[state];
  return (
    <button className="icon-button" onClick={copy} aria-label={label} title={label}>
      <Icon name={state === "copied" ? "check" : "copy"} />
      {state !== "idle" && <span role="status">{label}</span>}
    </button>
  );
}

const size = (bytes: number) => (bytes < 1_048_576 ? `${Math.ceil(bytes / 1024)} KB` : `${(bytes / 1_048_576).toFixed(1)} MB`);

/** A file that will be sent, with a preview if it is a picture. */
function Reference({ file, onRemove }: { file: File; onRemove: () => void }) {
  const [preview, setPreview] = useState<string | null>(null);
  useEffect(() => {
    if (!file.type.startsWith("image/")) return;
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return (
    <li className="reference">
      <span className="thumb">{preview ? <img src={preview} alt="" /> : <Icon name="page" />}</span>
      <span className="about">
        <span className="clip">{file.name}</span>
        <span className="muted num">{size(file.size)}</span>
      </span>
      <button type="button" className="icon-button" aria-label={`Remove ${file.name}`} onClick={onRemove}>
        <Icon name="close" />
      </button>
    </li>
  );
}

function Wish({ message }: { message: RequirementMessage }) {
  return (
    <li className="bubble mine">
      <span className="hidden">You</span>
      {message.text && <p className="wish">{message.text}</p>}
      {message.attachments.length > 0 && (
        <ul className="chips">
          {message.attachments.map((a) => (
            <li key={a.id}>
              <span className="chip" title={a.name}>
                <Icon name="clip" />
                <span className="clip">{a.name}</span>
              </span>
              {a.note && <p className="small muted">{a.note}</p>}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function Answer({ message, latest, onOption, onStop, onRetry }: {
  message: RequirementMessage; latest: boolean; onOption: (text: string) => void; onStop: () => void; onRetry: () => void;
}) {
  const router = useRouter();
  const { document: d, status } = message;
  if (status === "RUNNING") {
    return (
      <li className="bubble theirs">
        <div className="row spread">
          <span className="status" data-tone="live">
            {message.stage ?? "Starting"}
          </span>
          <button className="link" onClick={onStop}>
            Stop
          </button>
        </div>
      </li>
    );
  }
  if (!d) {
    return (
      <li className="bubble theirs">
        {status === "CANCELLED" ? <p className="muted">Stopped.</p> : <ErrorNote>{message.error}</ErrorNote>}
        {latest && (
          <div className="row">
            <button className="button" onClick={onRetry}>
              Try again
            </button>
          </div>
        )}
      </li>
    );
  }
  return (
    <li className="turn">
      <div className="bubble theirs">
        <span className="hidden">Sonio</span>
        <p>{d.reply}</p>
        <Requirement document={d} />
        {d.questions.length > 0 && (
          <section className="questions">
            <h3>Questions that would make this more precise</h3>
            {d.questions.map((q, i) => (
              <div key={i}>
                <p>{q.question}</p>
                {latest && (
                  <div className="row">
                    {q.options.map((o) => (
                      <button key={o} className="button small" onClick={() => onOption(`${q.question} ${o}`)}>
                        {o}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </section>
        )}
      </div>
      <div className="row">
        <CopyButton text={message.text} />
        <button className="button launch" onClick={() => router.push(`/?requirement=${message.id}`)}>
          Hand to Taskforce <Icon name="arrow" />
        </button>
      </div>
    </li>
  );
}

export default function RequirementGenerator() {
  const { version } = useEvents();
  const chats = useApi<RequirementChat[]>("/requirements/chats", version);
  const [chosen, setChosen] = useState<string | "new" | null>(null);
  const chatId = chosen === "new" ? null : (chosen ?? chats.data?.[0]?.id ?? null);
  const loaded = useApi<RequirementMessage[]>(chatId ? `/requirements/chats/${chatId}/messages` : null, version);
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const composer = useRef<HTMLFormElement>(null);
  const { busy, error, run } = useAction();
  const messages = chatId ? (loaded.data ?? []) : [];
  const last = messages.at(-1);
  const writing = last?.status === "RUNNING";
  const announcement = writing
    ? (last.stage ?? "Starting")
    : last?.role === "assistant"
      ? { DONE: "Requirement ready", CANCELLED: "Stopped", FAILED: "", RUNNING: "" }[last.status]
      : "";
  const seen = `${last?.id}${last?.status}`;

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [seen]);

  useEffect(() => {
    const element = composer.current;
    if (!element || !("ResizeObserver" in window)) return;
    // It covers the end of the conversation, so what gets the focus there has to stop above it.
    const observer = new ResizeObserver(() => document.documentElement.style.setProperty("--composer", `${element.offsetHeight + 30}px`));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const generate = () =>
    run(async () => {
      const sent = { text, files };
      setText("");
      setFiles([]);
      setNotice(null);
      let created: string | null = null;
      try {
        const id = chatId ?? (created = (await api<RequirementChat>("/requirements/chats", "POST")).id);
        const form = new FormData();
        form.set("text", sent.text);
        for (const f of sent.files) form.append("files", f);
        await upload(`/requirements/chats/${id}/messages`, form);
        setChosen(id);
      } catch (e) {
        // Nothing was stored, so everything goes back into the box, before what was typed meanwhile.
        setText((now) => [sent.text, now].filter(Boolean).join("\n"));
        setFiles((now) => [...sent.files, ...now].slice(0, MAX_FILES));
        if (created) await api(`/requirements/chats/${created}`, "DELETE").catch(() => undefined);
        throw e;
      } finally {
        loaded.reload();
        chats.reload();
      }
    });
  const remove = () => {
    if (chatId && confirm("Delete this conversation and its attachments? This cannot be undone.")) {
      void run(async () => {
        await api(`/requirements/chats/${chatId}`, "DELETE");
        setChosen(null);
        chats.reload();
      });
    }
  };
  const addFiles = (added: FileList | null) => {
    const all = [...files, ...Array.from(added ?? [])];
    setFiles(all.slice(0, MAX_FILES));
    const over = all.slice(MAX_FILES).map((f) => f.name);
    setNotice(over.length ? `At most ${MAX_FILES} files can be sent at once. Not added: ${over.join(", ")}` : null);
  };
  const carriesFiles = (e: DragEvent) => e.dataTransfer.types.includes("Files");
  const ready = !busy && !writing && (text.trim() !== "" || files.length > 0);

  return (
    <div
      className="chat"
      onDragOver={(e) => carriesFiles(e) && e.preventDefault()}
      onDrop={(e) => {
        if (!carriesFiles(e)) return; // dragged text goes into the box as usual
        e.preventDefault();
        addFiles(e.dataTransfer.files);
      }}
    >
      <p className="hidden" role="status">
        {announcement}
      </p>
      <header className="row spread">
        <h1>Blueprint</h1>
        <div className="row small">
          {(chats.data?.length ?? 0) > 0 && (
            <select className="inline" aria-label="Conversation" value={chatId ?? ""} onChange={(e) => setChosen(e.target.value || "new")}>
              {!chatId && <option value="">New conversation</option>}
              {chats.data?.map((c) => (
                <option key={c.id} value={c.id}>{`${c.title.slice(0, 60)}, ${day(c.created_at)}`}</option>
              ))}
            </select>
          )}
          {chatId && (
            <>
              <button className="icon-button" onClick={() => setChosen("new")}>
                <Icon name="plus" /> New conversation
              </button>
              <button className="icon-button" disabled={busy || writing} onClick={remove}>
                <Icon name="trash" /> Delete
              </button>
            </>
          )}
        </div>
      </header>
      <ol className="bubbles" aria-label="Conversation">
        {messages.length === 0 && (!chatId || loaded.data) && (
          <li className="hint muted">
            <Core active={busy} />
            Describe what you want to develop. You get a structured requirement back, which you can refine here and then hand to the agents.
          </li>
        )}
        {messages.map((m) =>
          m.role === "user" ? (
            <Wish key={m.id} message={m} />
          ) : (
            <Answer
              key={m.id}
              message={m}
              latest={m === last}
              onOption={(t) => {
                setText((old) => (old ? `${old}\n${t}` : t));
                input.current?.focus();
              }}
              onStop={() => void run(() => api(`/requirements/messages/${m.id}/cancel`, "POST"))}
              onRetry={() =>
                void run(async () => {
                  await api(`/requirements/messages/${m.id}/retry`, "POST");
                  loaded.reload();
                })
              }
            />
          ),
        )}
      </ol>
      <form
        ref={composer}
        className="composer"
        data-working={busy || writing}
        onSubmit={(e) => {
          e.preventDefault();
          if (ready) void generate();
        }}
      >
        <ErrorNote>{error ?? loaded.error ?? chats.error ?? notice}</ErrorNote>
        {files.length > 0 && (
          <ul className="references" aria-label="References">
            {files.map((f, i) => (
              <Reference key={`${f.name}${f.size}${i}`} file={f} onRemove={() => setFiles(files.filter((_, n) => n !== i))} />
            ))}
          </ul>
        )}
        <textarea
          ref={input}
          aria-label="What do you want to develop?"
          maxLength={20000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) e.currentTarget.form?.requestSubmit();
          }}
          placeholder={
            messages.length > 0
              ? "Say what should change, or answer a question."
              : "What should exist? Describe the software and the result you expect from it."
          }
        />
        <div className="tools">
          <input ref={picker} type="file" multiple accept={FILE_TYPES} hidden onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = "";
          }} />
          <button type="button" className="attach" onClick={() => picker.current?.click()}>
            <Icon name="clip" />
            <span>
              Add reference <span className="muted">PDF or image</span>
            </span>
          </button>
          <kbd className="muted">Ctrl + Enter</kbd>
          <button className="button launch" disabled={!ready}>
            {busy || writing ? "Forging" : messages.some((m) => m.document) ? "Refine blueprint" : "Forge blueprint"} <Icon name="arrow" />
          </button>
        </div>
      </form>
      <div ref={end} />
    </div>
  );
}
