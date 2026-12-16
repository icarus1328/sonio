"use client";

import { ErrorNote } from "@/components/ui";
import { words } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export default function SettingsPage() {
  const { data, error } = useApi<Record<string, unknown>>("/settings");
  return (
    <div className="stack wide">
      <div className="stack">
        <h1>Protocols</h1>
        <p className="muted prose">
          The settings in use. To change one, edit <code>.env</code> in the platform folder and restart the backend. Models are configured in Neural Core.
        </p>
      </div>
      <ErrorNote>{error}</ErrorNote>
      {data && (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Setting</th><th>Value</th><th>Name in .env</th></tr></thead>
            <tbody>
              {Object.entries(data).map(([k, v]) => (
                <tr key={k}>
                  <td>{words(k)}</td>
                  <td><code>{Array.isArray(v) ? v.join(", ") : String(v)}</code></td>
                  <td><code className="muted">AEP_{k.toUpperCase()}</code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
