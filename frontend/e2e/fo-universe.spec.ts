import path from 'node:path'
import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Settings > F&O stocks, through the real API with downloading off (as in CI): an administrator loads
// trimmed copies of NSE's two files (backend/tests/fixtures/fo_universe), sees the one stock left without
// a sector rather than guessed, finds a stock by name, symbol or sector, and has a malformed file refused
// with the reason. Another role reads the list and is offered nothing to change.

test.describe.configure({ mode: 'serial' })

const FIXTURES = path.resolve(__dirname, '../../backend/tests/fixtures/fo_universe')
const table = (page: import('@playwright/test').Page) => page.getByRole('table', { name: 'F&O stocks and indices' })

test('an administrator loads the list and the sectors from NSE’s files', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/fo-stocks')

  // Downloading is off here: the button is still offered, and the server says why it cannot.
  await page.getByRole('button', { name: 'Refresh now' }).click()
  await expect(page.getByTestId('fo-refresh-result')).toHaveAttribute('data-tone', 'warn')
  await expect(page.getByTestId('fo-refresh-result')).toContainText('switched off')

  await page.getByRole('button', { name: 'Show: NSE not answering?' }).click()
  await page.getByLabel('Load the file: Stocks and lot sizes').setInputFiles(path.join(FIXTURES, 'fo_mktlots_trimmed.csv'))
  const loaded = page.getByTestId('fo-file-result')
  await expect(loaded).toContainText('fo_mktlots_trimmed.csv is loaded. 7 stocks and 6 indices')
  await page.getByLabel('Load the file: Sectors').setInputFiles(path.join(FIXTURES, 'nifty_total_market_trimmed.csv'))
  await expect(loaded).toContainText('nifty_total_market_trimmed.csv is loaded.')

  await expect(page.getByTestId('fo-status').getByRole('heading')).toHaveText('7 stocks and 6 indices')
  await expect(page.getByText('1 stock has no sector, because NSE’s sector list does not name it: TMPV.')).toBeVisible()
  await expect(table(page).locator('tr[data-symbol="TMPV"]')).toContainText('No sector')
  await expect(table(page).locator('tr[data-symbol="NIFTY"]')).toContainText('Index')
  await expect(table(page).locator('tr[data-symbol="HDFCBANK"]')).toContainText('650')
  await expect(table(page).locator('tr[data-symbol="HDFCBANK"]')).toContainText('Financial Services')

  // Symbol, name or sector: FINNIFTY is "NIFTY FINANCIAL SERVICES", the two banks are in that sector.
  const find = page.getByRole('searchbox', { name: 'Find a stock' })
  await find.fill('financial')
  await expect(page.getByText('3 of 13 match.')).toBeVisible()
  await expect(table(page).locator('tr[data-symbol]')).toHaveCount(3)
  await find.fill('no sector')
  await expect(page.getByText('1 of 13 match.')).toBeVisible()
  await page.screenshot({ path: 'test-results/settings-fo-stocks.png', fullPage: true })
})

test('a file laid out differently is refused with the reason and changes nothing', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/fo-stocks')
  await expect(table(page)).toBeVisible()

  await page.getByRole('button', { name: 'Show: NSE not answering?' }).click()
  await page.getByLabel('Load the file: Stocks and lot sizes').setInputFiles({
    name: 'lots.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('Symbol,Lot\nINFY,400\n'),
  })
  const refused = page.getByTestId('fo-file-result')
  await expect(refused).toHaveAttribute('data-tone', 'warn')
  await expect(refused).toContainText('The file was not loaded')
  await expect(refused).toContainText('UNDERLYING, SYMBOL')
  await expect(page.getByTestId('fo-status').getByRole('heading')).toHaveText('7 stocks and 6 indices')
})

test('another role reads the list but is offered nothing to change', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings/fo-stocks')

  await expect(table(page)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Refresh now' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /NSE not answering/ })).toHaveCount(0)
})
