"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API, api } from "./api";
import type { PlatformEvent } from "./types";

interface Loaded<T> {
  data: T | null;
  error: string | null;
  reload: () => void;
}

/** Load a resource, and load it again when `version` changes or every `everyMs`. Old data stays visible meanwhile. */
export function useApi<T>(path: string | null, version: number = 0, everyMs?: number): Loaded<T> {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({
    path, data: null, error: null,
  });
  const [manual, setManual] = useState(0);
  useEffect(() => {
    if (!path) return;
    let active = true;
    const load = () =>
      api<T>(path).then(
        (data) => active && setState({ path, data, error: null }),
        (e: Error) => active && setState((old) => ({ path, data: old.path === path ? old.data : null, error: e.message })),
      );
    load();
    const timer = everyMs ? setInterval(load, everyMs) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [path, version, manual, everyMs]);
  const reload = useCallback(() => setManual((n) => n + 1), []);
  return { data: state.path === path ? state.data : null, error: state.error, reload };
}

/** The live activity stream. `version` changes shortly after new events, to trigger reloads without flooding. */
export function useEvents(projectId?: string): { events: PlatformEvent[]; version: number; connected: boolean } {
  const [events, setEvents] = useState<PlatformEvent[]>([]);
  const [version, setVersion] = useState(0);
  const [connected, setConnected] = useState(false);
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    const query = projectId ? `?project_id=${projectId}` : "";
    const merge = (incoming: PlatformEvent[]) =>
      setEvents((old) => {
        const byId = new Map([...old, ...incoming].map((e) => [e.id, e]));
        return [...byId.values()].sort((a, b) => a.id - b.id).slice(-400);
      });
    const history = () =>
      api<PlatformEvent[]>(`/events${query ? `${query}&` : "?"}limit=300`).then(merge, () => undefined);
    const source = new EventSource(`${API}/events/stream${query}`);
    source.onopen = () => {
      setConnected(true);
      setVersion((n) => n + 1);
      void history();
    };
    source.onerror = () => setConnected(false);
    source.onmessage = (message) => {
      merge([JSON.parse(message.data) as PlatformEvent]);
      pending.current ??= setTimeout(() => {
        pending.current = null;
        setVersion((n) => n + 1);
      }, 400);
    };
    return () => {
      source.close();
      if (pending.current) clearTimeout(pending.current);
      pending.current = null;
    };
  }, [projectId]);
  return { events, version, connected };
}

/** Run an action, exposing whether it is running and why it failed. */
export function useAction(after?: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(
    async (action: () => Promise<unknown>) => {
      setBusy(true);
      setError(null);
      try {
        await action();
        after?.();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(false);
      }
    },
    [after],
  );
  return { busy, error, run };
}

export function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);
  return now;
}
