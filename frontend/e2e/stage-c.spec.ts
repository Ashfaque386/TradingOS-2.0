import { expect, test } from '@playwright/test'
import { openPage } from './pages'
import { E2E_USERS, login } from './utils'

// One pipeline, stage C: Playbooks opens its section on the orchestrator's playbooks, Backtests
// backtests them, and the Team page says what each agent did for the orchestrator today. The test
// backend has no orchestrator trade and no backtest, so each says so.

test('Playbooks opens on the three playbooks, their steps and what they trade under', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy')
  for (const name of ['Opening-range breakout', 'Order-block retest', 'Liquidity-sweep reversal']) {
    await expect(page.getByRole('heading', { name, level: 2 })).toBeVisible()
  }
  await expect(page.getByText('none closed').first()).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Before every trade' })).toBeVisible()
  await expect(page.getByRole('row', { name: /Most a trade may lose \(two people change it\)/ })).toContainText('₹2,500')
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

test('the Team page says what each agent did for the orchestrator today', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/agents')
  await expect(page.getByRole('heading', { name: 'Today’s work for the orchestrator'.replace('’', "'") })).toBeVisible()
  await expect(page.getByText(/No agent has decided anything today yet|decision/).first()).toBeVisible()
})
