export const API = process.env.NEXT_PUBLIC_AEP_API ?? "http://127.0.0.1:8400/api";

export class ApiError extends Error {}

export function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  return send(path, {
    method,
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** Send a form with files. The browser adds the content type with its boundary. */
export const upload = <T>(path: string, form: FormData): Promise<T> => send(path, { method: "POST", body: form });

async function send<T>(path: string, request: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API + path, request);
  } catch {
    throw new ApiError("The backend is not responding. Start it with scripts\\start.ps1.");
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = Array.isArray(data?.detail) ? data.detail.map((d: { msg: string }) => d.msg).join(" ") : null;
    throw new ApiError(data?.error?.message ?? detail ?? `The request failed (${response.status}).`);
  }
  return data as T;
}
