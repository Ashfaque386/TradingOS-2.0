import { defineConfig, devices } from '@playwright/test'

// Build Spec §21-22 hardening pass: a real Playwright suite against the
// actual FastAPI backend + Next.js frontend + Postgres/Redis, not mocked
// network responses. This repo's sandbox has no reachable Docker daemon
// (see backend/src/engine/sandbox/factory.py's own gVisor fallback for
// the same constraint elsewhere), so these tests run against services
// started directly on the host (see e2e/README.md) rather than
// `docker compose up`. baseURL/API port here must match e2e/README.md.
// The smoke set (`E2E_SMOKE=1 pnpm test:e2e`): a few specs per main screen, run on every push
// so a broken page or sign-in fails in minutes. The whole suite runs nightly, in shards
// (.github/workflows/ci-nightly.yml). Keep it to about fifty tests: add a spec here only when a
// screen has none.
// layout.spec.ts runs nightly only: its page sweeps took 4.4 of the smoke run's 8.7 minutes.
export const SMOKE_SPECS = [
  'today',
  'register',
  'kill-switch',
  'paper-trading-desk',
  'settings-sections',
  'analysis',
  'agent-fleet',
  'backtests',
  'csp',
  'portfolio',
  'notification-channels',
]

const smoke = process.env.E2E_SMOKE === '1'

export default defineConfig({
  testDir: './e2e',
  ...(smoke ? { testMatch: SMOKE_SPECS.map((name) => `${name}.spec.ts`) } : {}),
  // Puts config/tradingos.config.json back as it was before the run (the gateway specs edit it).
  globalSetup: './e2e/global-setup.ts',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  retries: 0,
  workers: 1,
  // In CI the `github` reporter also writes each failure (spec name and error) as a run
  // annotation, which shows on the run page without signing in to read the job log.
  reporter: process.env.CI ? [['list'], ['github']] : [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:3010',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH ?? '/opt/pw-browsers/chromium',
    },
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
})
