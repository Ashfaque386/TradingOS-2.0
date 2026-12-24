import path from 'node:path'
import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Settings > F&O universe, through the real API with downloading off (as in CI): an administrator
// uploads trimmed copies of NSE's two files (backend/tests/fixtures/fo_universe), sees where each
// fact came from and the one stock left unclassified rather than guessed, and has a malformed file
// refused with the reason. Another role reads the list and is offered nothing to change.

test.describe.configure({ mode: 'serial' })

const FIXTURES = path.resolve(__dirname, '../../backend/tests/fixtures/fo_universe')
const section = (page: import('@playwright/test').Page) => page.getByTestId('fo-universe-section')

test('an administrator loads the list and the sectors from NSE files and reads where each came from', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=universe')
  const universe = section(page)
  await expect(universe.getByRole('heading', { name: 'F&O universe' })).toBeVisible()

  // Downloading is off in the test stack, so the refresh button says why it cannot be used.
  await expect(universe.getByRole('button', { name: 'Refresh from NSE now' })).toBeDisabled()

  await universe.getByLabel('Upload fo_mktlots.csv').setInputFiles(path.join(FIXTURES, 'fo_mktlots_trimmed.csv'))
  await expect(universe.getByRole('status')).toContainText('fo_mktlots_trimmed.csv loaded: 6 indices and 7 stocks listed')
  await universe.getByLabel('Upload sector file').setInputFiles(path.join(FIXTURES, 'nifty_total_market_trimmed.csv'))
  await expect(universe.getByRole('status')).toContainText('nifty_total_market_trimmed.csv loaded')
  await expect(universe.getByRole('status')).toContainText('1 unclassified')

  const sources = universe.getByRole('list', { name: 'Where the universe comes from' })
  await expect(sources).toContainText(`6 indices and 7 stocks, from uploaded by ${E2E_USERS.admin.email}`)
  await expect(sources).toContainText('1 unclassified (not in that file, so not guessed): TMPV.')
  await expect(sources).toContainText('Not cross-checked')

  const table = universe.getByRole('table', { name: 'F&O underlyings' })
  await expect(table.getByRole('row', { name: /^TMPV / })).toContainText('Unclassified')
  await expect(table.getByRole('row', { name: /^NIFTY NIFTY 50/ })).toContainText('Index')
  await expect(table.getByRole('row', { name: /^HDFCBANK / })).toContainText('650 (DEC-26)')
  await expect(table.getByRole('row', { name: /^HDFCBANK / })).toContainText('Financial Services')

  // Symbol, name or sector: FINNIFTY is "NIFTY FINANCIAL SERVICES", the two banks are in that sector.
  await universe.getByLabel('Find an underlying').fill('financial')
  await expect(universe).toContainText('3 of 13 shown.')
  await expect(table.getByRole('row')).toHaveCount(4) // the header, FINNIFTY, HDFCBANK, UJJIVANSFB
  await universe.getByLabel('Find an underlying').fill('unclassified')
  await expect(universe).toContainText('1 of 13 shown.')
  await page.screenshot({ path: 'test-results/fo-universe.png', fullPage: true })
})

test('a file laid out differently is refused with the reason and changes nothing', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=universe')
  const universe = section(page)
  await expect(universe.getByRole('table', { name: 'F&O underlyings' })).toBeVisible()

  await universe.getByLabel('Upload fo_mktlots.csv').setInputFiles({
    name: 'lots.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('Symbol,Lot\nINFY,400\n'),
  })
  await expect(universe.getByRole('status')).toContainText('The file was not loaded')
  await expect(universe.getByRole('status')).toContainText('UNDERLYING, SYMBOL')
  await expect(universe.getByRole('list', { name: 'Where the universe comes from' })).toContainText('6 indices and 7 stocks')
})

test('another role reads the universe but is offered nothing to change', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings?section=universe')
  const universe = section(page)

  await expect(universe.getByRole('table', { name: 'F&O underlyings' })).toBeVisible()
  await expect(universe).toContainText('Read-only — SystemAdministrator role required to load the universe.')
  await expect(universe.getByRole('button', { name: 'Refresh from NSE now' })).toHaveCount(0)
  await expect(universe.getByLabel('Upload fo_mktlots.csv')).toHaveCount(0)
})
