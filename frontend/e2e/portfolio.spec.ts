import { expect, test, type Route } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Portfolio (one pipeline): today's book from the orchestrator's own trades, paper and live, and what
// the open ones tie up. The test backend has no orchestrator trade, so the open-trade answer is
// stubbed to show the table.

function respond(route: Route, body: unknown) {
  return route.fulfill({
    status: 200,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
    body: JSON.stringify(body),
  })
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('the book reads the orchestrator: paper and live apart, after costs', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/trades/portfolio')
  await expect(page.getByRole('heading', { name: 'Portfolio', level: 1 })).toBeVisible()
  const book = page.getByLabel("Today's book")
  for (const label of ['Paper, after costs', 'paper trades open', 'live, after costs', 'live trades open']) {
    await expect(book.getByText(label, { exact: true })).toBeVisible()
  }
  await expect(page.getByText(/As of \d{1,2} \w{3} \d{4}, \d{1,2}:\d{2} [AP]M India time/)).toBeVisible()
  await expect(page.getByText('No trade is open.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Recommendations' })).toHaveCount(0)
})

test('the open trades are listed with what each ties up', async ({ page }) => {
  await page.route('**/api/v1/portfolio/risk-metrics', (route) =>
    respond(route, {
      as_of: '2026-12-15T05:00:00Z', open_position_count: 2, total_exposure: 75_000,
      exposure_by_position: [
        { mode: 'paper', playbook: 'orb', symbol: 'SBIN', instrument: 'equity', exposure: 50_000 },
        { mode: 'live', playbook: 'ob_retest', symbol: 'TCS', instrument: 'equity', exposure: 25_000 },
      ],
      largest_position_concentration_pct: 66.67, broker_configured: false, margin_utilization_pct: null,
    }),
  )
  await login(page, E2E_USERS.pm)
  await page.goto('/trades/portfolio')
  await expect(page.getByText(/2 open, ₹75,000 in all; the largest is 66.7% of it\./)).toBeVisible()
  const rows = page.getByRole('table').getByRole('row')
  await expect(rows.nth(1)).toContainText('SBIN')
  await expect(rows.nth(1)).toContainText('Opening-range breakout')
  await expect(rows.nth(2)).toContainText('Live')
})
