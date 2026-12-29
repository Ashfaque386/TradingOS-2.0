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
  await expect(limits.locator('dl > div', { hasText: 'Most an index option may cost' })).toContainText('₹20,000')
  // A choice reads as Settings names it, and an index's own filter, unset, is the stocks' one.
  await expect(limits.locator('dl > div', { hasText: 'NIFTY and BANKNIFTY setups' })).toContainText('Leave out')
  await expect(limits.locator('dl > div', { hasText: 'Least expected result, NIFTY and BANKNIFTY' })).toContainText('As for stocks')
})

const way = (fits: boolean, words: string, over = {}) => ({ fits, words, loss: null, tied_up: null, ...over })
const FITS = {
  day: '2026-12-24', max_loss: 2500, position: 50000, counts: { names: 2, shares: 1, futures: 0, options: 1 },
  rows: [
    { symbol: 'DEARCO', is_index: false, price: 60000, lot: 25, share: way(false, 'One share costs ₹60,000'), future: way(false, 'One lot is worth ₹15,00,000'), up: way(false, 'Every option trade can lose more'), down: way(false, 'Every option trade can lose more') },
    { symbol: 'UPCO', is_index: false, price: 1000, lot: 50, share: way(true, 'One share costs ₹1,000', { tied_up: 1000 }), future: way(false, 'One lot is worth ₹50,300', { tied_up: 50300 }), up: way(true, 'Buy 1000 CE and sell 1010 CE: one lot can lose ₹412', { loss: 412 }), down: way(false, 'Too big') },
  ],
}

test('Playbooks lists what fits the money, and says the trade for a name picked', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy')
  // no closing prices are kept on the test backend
  await expect(page.getByRole('region', { name: 'What fits your money' })).toContainText('No closing prices are kept yet.')

  await page.route('**/api/v1/research/fits', (route) =>
    route.fulfill({ json: FITS, headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' } }),
  )
  await page.reload()
  const fits = page.locator('section.fits')
  await expect(fits).toContainText('₹2,500 the most a trade may lose, ₹50,000 the most it may hold')
  await expect(fits.getByRole('button', { name: 'UPCO' })).toBeVisible()
  await expect(fits.getByRole('button', { name: 'DEARCO' })).toHaveCount(0) // nothing fits it
  await fits.getByRole('button', { name: 'UPCO' }).click()
  await expect(fits.getByLabel('UPCO, each way of trading it')).toContainText('Buy 1000 CE and sell 1010 CE: one lot can lose ₹412')
  await fits.getByRole('button', { name: 'All', exact: true }).click()
  await fits.getByRole('searchbox', { name: 'Find a name' }).fill('dear')
  await expect(fits.getByRole('button', { name: 'DEARCO' })).toBeVisible()
  await expect(fits.getByRole('button', { name: 'UPCO' })).toHaveCount(0)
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
