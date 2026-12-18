import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  timeout: 30_000,
  use: {
    baseURL: "http://127.0.0.1:15731",
    trace: "on-first-retry",
  },
  webServer: [
    {
      command: "cd ../backend && SUPER_TODO_AGENT_ENABLED=false SUPER_TODO_DATABASE_URL=sqlite:///../data/e2e.db uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 18031",
      url: "http://127.0.0.1:18031/api/v1/health",
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "pnpm dev --strictPort --mode e2e --host 127.0.0.1",
      url: "http://127.0.0.1:15731",
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], channel: "chrome" } }],
});
