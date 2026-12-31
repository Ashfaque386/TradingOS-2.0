import { type Page, type Route, expect, test } from '@playwright/test'
import { openPage } from './pages'
import { E2E_USERS, login } from './utils'

const DAY = '2026-12-24'
const score = (trades: number, avg_r: number) => ({ trades, won: Math.round(trades / 2), net: avg_r * 1000, avg_r, gross_r: avg_r + 0.15, cost_r: 0.15, by_playbook: {} })
const judged = { part: 3, train: ['2026-10-01', '2026-11-30'], test: ['2026-12-01', DAY], picked: 'position cap 20%', picked_out_of_sample: score(30, 0.2), current_out_of_sample: score(28, 0.02) }
const proposal = (over: object) => ({
  id: 'p1', study_id: 's1', key: 'orchestrator_max_position_pct', current: 10, proposed: 20, reason: 'Proposed: the position cap from 10% to 20%.',
  evidence: {}, status: 'pending', decided_by: null, decided_at: null, created_at: `${DAY}T20:00:00Z`, risk_limit: true, needs_second_person: false, ...over,
})
const STUDY = {
  id: 's1', status: 'done', requested_by: 'the evening job', started_at: `${DAY}T14:00:00Z`, finished_at: `${DAY}T14:50:00Z`, first_day: '2026-10-01', last_day: DAY, days: 60, params: {}, report: 'r', error: null,
  results: {
    setups: 900, verdict: 'Proposed: the position cap from 10% to 20%.',
    overall: { current: score(60, 0.01), 'position cap 20%': score(64, 0.18), 'target 1.8R': score(59, 0.05) },
    walk_forward: { steps: [judged], picked_out_of_sample: judged.picked_out_of_sample, current_out_of_sample: judged.current_out_of_sample, picks: { 'position cap 20%': 2 } },
    ideas_shown: ['2026-10-01', '2026-11-12'], ideas_note: null,
    ideas: [
      { name: 'target 1.8R', key: 'target_r', value: 1.8, why: 'Most trades end before the target.', refused: null, unseen: score(30, 0.11), current_unseen: score(28, 0.02) },
      { name: 'target 9R', key: 'target_r', value: 9, why: 'Let winners run.', refused: 'outside the range set for it' },
    ],
  },
}

// Research (Phase 6): the off-day studies of the playbooks. With none run yet the page says when the
// first will run and, for a role that may, offers to run one now; a read-only role is not offered it.

test('Research opens on the playbook studies, and says when the first will run', async ({ page }) => {
  // Stated, not left to the test backend: on a day without a session its own job starts a study half an
  // hour in, so a long run on a weekend or a holiday would find one here.
  await page.route('**/api/v1/research/studies', (route) =>
    route.fulfill({
      json: [],
      headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
    }),
  )
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy/research')
  await expect(page.getByRole('heading', { name: 'Research', level: 1 })).toBeVisible()
  await expect(page.getByText('Nothing changes until you approve it.')).toBeVisible()
  await expect(page.getByText(/No study yet\. The first runs on its own tonight after 7 PM/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toBeEnabled()
})

/** Answers the studies with one that has ideas and a proposal, and an approval as the server would. */
async function withStudy(page: Page) {
  const headers = (route: Route) => ({ 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' })
  await page.route('**/api/v1/research/studies', (route) => route.fulfill({ json: [{ ...STUDY, proposals: [proposal({})] }], headers: headers(route) }))
  await page.route('**/api/v1/research/proposals/p1/approve', (route) =>
    route.request().method() === 'OPTIONS' ? route.continue() : route.fulfill({ json: proposal({ status: 'approved', needs_second_person: true }), headers: headers(route) }),
  )
}

test('the AI’s ideas say how they did on days it was not shown, and a money limit is asked for', async ({ page }) => {
  await withStudy(page)
  await login(page, E2E_USERS.risk)
  await openPage(page, '/strategy/research')
  const ideas = page.getByRole('region', { name: 'What the AI asked to try' })
  await expect(ideas).toContainText('It was shown how the settings did from 1 Oct to 12 Nov 2026, and nothing after that.')
  await expect(ideas).toContainText('Better than your settings')
  await expect(ideas).toContainText('+0.11R over 30 trades on the days after, your settings +0.02R over 28 trades')
  await expect(ideas).toContainText('Not tried: outside the range set for it')

  const waiting = page.getByRole('region', { name: 'Waiting for you' })
  await expect(waiting.getByRole('heading', { level: 3 })).toHaveText('Largest position, in % of the capital: 10 to 20')
  await waiting.getByRole('button', { name: 'Approve…' }).click()
  await expect(waiting).toContainText('nothing changes until someone else agrees')
  await waiting.getByRole('button', { name: 'Ask for the change' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'in force once someone else agrees' })).toBeVisible()
})

test('a portfolio manager reads a proposed money limit but does not decide it', async ({ page }) => {
  await withStudy(page)
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy/research')
  const waiting = page.getByRole('region', { name: 'Waiting for you' })
  await expect(waiting).toContainText('An administrator or a risk manager approves or rejects it.')
  await expect(waiting.getByRole('button')).toHaveCount(0)
})

const rule = (over: object) => ({
  id: 'r1', name: 'Opening-range break', does: 'd', universe: 'stocks', traded_on: 'the F&O stocks, bought or sold and closed the same day',
  settings: { 'minutes the range is taken over': 15, 'target, times the stop\u2019s distance; none: held to 3:10 PM': null }, source: 'standard', why: '', status: 'done', passed: false, error: null, tested_at: `${DAY}T16:00:00Z`,
  results: {
    why: 'it loses money after costs', hidden: null, names: 210,
    shown: { trades: 13744, won: 5000, net: -90000, avg_r: -0.12, gross_r: 0.03, t: -8.8 },
    years: [-1, -1, 1, -1].map((net) => ({ to: DAY, trades: 3000, won: 1000, net, avg_r: net / 10, gross_r: 0, t: -2 })),
  },
  ...over,
})
const history = { wanted: 227, started: 227, complete: 227, years: 5, days: 1240, last_session: DAY, through: DAY, running: false, at: null, note: null, failed: {} }

test('every new rule tested is listed with what it came to, a pass first', async ({ page }) => {
  await page.route('**/api/v1/research/rules', (route) =>
    route.fulfill({
      json: {
        history, testing: null, note: null,
        tests: [
          rule({}),
          rule({
            id: 'r2', name: 'Dip in a rising trend', traded_on: 'the F&O stocks, bought and kept for days', source: 'agent', why: 'Few, larger trades.', passed: true,
            results: { ...rule({}).results, why: 'it made money after costs in 5 of 5 years, the hidden one among them', shown: { trades: 900, won: 520, net: 41000, avg_r: 0.14, gross_r: 0.2, t: 3.4 } },
          }),
          rule({ id: 'r3', status: 'waiting', results: {}, passed: null }),
        ],
      },
      headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
    }),
  )
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy/research')
  const rules = page.getByRole('region', { name: 'New rules: 1 of 2 passes' })
  await expect(rules).toContainText('Prices of 227 names are here, up to 24 Dec 2026. 1 test still to run.')
  const rows = rules.locator('tbody tr')
  await expect(rows).toHaveCount(2)
  await expect(rows.first()).toContainText('Dip in a rising trend')
  await expect(rows.first()).toContainText('Passed: it made money after costs in 5 of 5 years, the hidden one among them.')
  await expect(rows.first()).toContainText('The AI asked for it: Few, larger trades.')
  await expect(rows.last()).toContainText('−0.12R')
  await expect(rows.last()).toContainText('13,744 trades')
  await expect(rows.last()).toContainText('1 of 4')
  await expect(rows.last()).toContainText('none')
})

test('with no prices yet, the page says when the rules are tested', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy/research')
  await expect(page.getByRole('region', { name: 'New rules' })).toContainText('No rule is tested yet.')
})

test('an administrator sets how far the research may go; others read it', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await openPage(page, '/strategy/research')
  await page.getByRole('button', { name: 'Show: What the research may try' }).click()
  const highest = page.getByRole('textbox', { name: 'Target, highest' })
  const save = page.getByRole('button', { name: 'Save the ranges' })
  await expect(highest).toHaveValue('4')
  await expect(save).toBeDisabled()
  await highest.fill('40')
  await expect(page.getByText('It must stay within 0.5 to 10.')).toBeVisible()
  await expect(save).toBeDisabled()
  try {
    await highest.fill('3')
    await save.click()
    await expect(page.getByText('Saved. The next study uses them.')).toBeVisible()
    await page.reload()
    await page.getByRole('button', { name: 'Show: What the research may try' }).click()
    await expect(highest).toHaveValue('3')
  } finally {
    await highest.fill('4')
    await save.click()
    await expect(page.getByText('Saved. The next study uses them.')).toBeVisible()
  }
})

test('a read-only role reads the studies but is not offered to run one', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/strategy/research')
  await expect(page.getByRole('heading', { name: 'Research', level: 1 })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Show: What the research may try' }).click()
  await expect(page.getByText('An administrator changes these.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save the ranges' })).toHaveCount(0)
})
