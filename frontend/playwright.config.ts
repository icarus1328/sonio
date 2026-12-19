import path from "node:path";
import { defineConfig } from "@playwright/test";

const backend = path.resolve(__dirname, "../backend");
const env = { AEP_DIST_DIR: ".next-e2e", NEXT_PUBLIC_AEP_API: "http://127.0.0.1:8401/api", NEXT_TELEMETRY_DISABLED: "1" };

export default defineConfig({
  testDir: "e2e",
  workers: 1, // the tests share one backend with one scripted model
  timeout: 180_000,
  expect: { timeout: 15_000 },
  // Uses the Microsoft Edge that comes with Windows, so no browser is downloaded.
  use: { actionTimeout: 30_000, baseURL: "http://127.0.0.1:3401", channel: "msedge", screenshot: "only-on-failure", trace: "retain-on-failure" },
  webServer: [
    {
      command: `"${path.join(backend, ".venv/Scripts/python.exe")}" tests/e2e_server.py`,
      cwd: backend,
      url: "http://127.0.0.1:8401/api/health",
      timeout: 180_000, // loading the libraries can take a minute when they are not in memory
    },
    { command: "npx next build && npx next start -p 3401 -H 127.0.0.1", env, url: "http://127.0.0.1:3401", timeout: 180_000 },
  ],
});
