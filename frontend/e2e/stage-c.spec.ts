import { expect, test } from '@playwright/test'
import { openPage } from './pages'
import { E2E_USERS, login } from './utils'

// One pipeline, stage C: Playbooks opens its section on the orchestrator's playbooks, Backtests
// backtests them, and the Team page says what each agent did today or is there to do. The test
// backend has no trade and no backtest, so each says so.

test('Playbooks opens on the three playbooks, their steps and what they trade under', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy')
  for (const name of ['Opening-range breakout', 'Order-block retest', 'Liquidity-sweep reversal']) {
    await expect(page.getByRole('heading', { name, level: 2 })).toBeVisible()
  }
  await expect(page.getByText('None closed').first()).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Before every trade' })).toBeVisible()
  // The money limits stand apart from the settings one person may change.
  const limits = page.getByRole('region', { name: 'What they trade under' })
  await expect(limits).toContainText('Money limits, which two people change')
  await expect(limits.locator('dl > div', { hasText: 'Most a trade may lose' })).toContainText('₹2,500')
})

test('Backtests backtests the playbooks, and a read-only role is not offered to run one', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/strategy/backtests')
  await expect(page.getByRole('heading', { name: 'Backtests', level: 1 })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'A new backtest' })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Playbooks' }).getByRole('checkbox')).toHaveCount(3)
  await expect(page.getByText('No backtest yet.')).toBeVisible()
  await page.context().clearCookies()
  await login(page, E2E_USERS.auditor)
  await page.goto('/strategy/backtests')
  await expect(page.getByRole('heading', { name: 'Backtests', level: 1 })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run the backtest' })).toHaveCount(0)
})

test('the Team page says what each agent did today, or is there to do', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/agents')
  await expect(page.getByText(/^\d+ agents work for the desk; (none has done anything yet today|\d+ worked today)\./)).toBeVisible()
  const portfolioManager = page.getByRole('button', { name: /^Portfolio Manager/ })
  await expect(portfolioManager).toContainText(/Sizes each trade|\d{1,2}:\d{2} [AP]M: /)
  // An agent with no daily task is not made to look busy.
  await page.getByRole('button', { name: /^When asked/ }).click()
  await expect(page.locator('.agent-row').first()).toContainText('Works when a person asks.')
  await expect(portfolioManager).toHaveCount(0)
})
