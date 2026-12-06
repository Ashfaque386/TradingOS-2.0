import { expect, test, type Page } from '@playwright/test'
import { formatDay } from '../lib/screener-board'
import { E2E_USERS, login, parseSeedOutput, runSeedScript } from './utils'

// The Screener section against a real backend and frontend. Every role reaches it; each view keeps
// the not-advice notice. backend/scripts/seed_e2e_screener.py leaves one screened session of six
// made-up stocks (symbols starting E2E) in the test database and lake, through the Screener's own
// after-the-close code: a past session's FINAL board, which the API reports as not live and the pages
// must label so. The test backend runs with the minute Screener switched off (its default), so the
// status says that too. The fixture is removed again after the file.

const VIEWS = [
  { link: 'Liquidity Board', path: '/screener' },
  { link: 'Order Block Chart', path: '/screener/chart' },
  { link: 'Market Overview', path: '/screener/overview' },
  { link: 'Method', path: '/screener/method' },
]
const SEED_ENV = { TRADINGOS_E2E_SEED: '1' }

let seed: Record<string, string>

test.beforeAll(() => {
  seed = parseSeedOutput(runSeedScript('seed_e2e_screener.py', [], SEED_ENV))
  expect(seed.bullish).toBe('E2EUPA,E2EUPB')
  expect(seed.bearish).toBe('E2EDNA,E2EDNB')
})

test.afterAll(() => {
  runSeedScript('seed_e2e_screener.py', ['--remove'], SEED_ENV)
})

async function noSidewaysScroll(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(0)
}

for (const [name, user] of Object.entries(E2E_USERS)) {
  test(`the ${name} role opens the Screener from the sidebar`, async ({ page }) => {
    await login(page, user)
    await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Screener' }).first().click()
    await expect(page).toHaveURL('/screener')
    await expect(page.getByRole('heading', { level: 1, name: 'Liquidity Board' })).toBeVisible()
  })
}

test('every view keeps the not-advice notice', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')
  const views = page.getByRole('navigation', { name: 'Screener views' })
  for (const view of VIEWS) {
    await views.getByRole('link', { name: view.link, exact: true }).click()
    await expect(page).toHaveURL(view.path)
    await expect(page.getByRole('heading', { level: 1, name: view.link })).toBeVisible()
    await expect(views.getByRole('link', { name: view.link, exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(page.getByRole('complementary', { name: 'Not investment advice' })).toContainText('Analytics, not investment advice')
  }
})

test('the board shows the last session’s final board, labelled not live, with both sides ranked', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')

  await expect(page.getByTestId('screener-state')).toHaveText('Switched off')
  const notices = page.getByRole('status', { name: 'Screener notices' })
  await expect(notices).toContainText('switched off (Settings > Operating values)')
  await expect(notices).toContainText(`Final board of ${formatDay(seed.day)}`)
  await expect(notices).toContainText('Not live')

  const bullish = page.getByRole('region', { name: 'Bullish board, scrolls sideways' })
  const bearish = page.getByRole('region', { name: 'Bearish board, scrolls sideways' })
  const bullRows = bullish.getByRole('row')
  await expect(bullRows).toHaveCount(3) // header and two stocks
  await expect(bullRows.nth(1)).toContainText('E2EUPA')
  await expect(bullRows.nth(1).getByRole('cell').first()).toHaveText('1')
  await expect(bullRows.nth(2)).toContainText('E2EUPB')
  await expect(bullRows.nth(1)).toContainText('E2E Fixture Sector One')
  await expect(bearish.getByRole('row').nth(1)).toContainText('E2EDNA')
  // A first board: every rank is new. Components the fixture cannot have are named, never 0.
  await expect(bullRows.nth(1)).toContainText('New')
  await expect(bullRows.nth(1)).toContainText('Not computed: OI, volume')
  await expect(bullRows.nth(1).getByRole('img')).toHaveAttribute('aria-label', /OI not computed; Momentum \d+ of 100/)
})

test('find a stock: its rank, or why it is on neither board', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')
  const finder = page.getByRole('region', { name: 'Find a stock' })
  await expect(finder).toContainText('2 stocks are on neither board this minute.')
  await expect(finder.getByRole('list', { name: 'Why stocks are on neither board' })).toContainText('insufficient data: 1')

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('chop')
  const results = finder.getByRole('list', { name: 'Matching stocks' })
  await expect(results).toContainText('E2ECHOP')
  await expect(results).toContainText('On neither board: no clear direction')

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('e2edn')
  await expect(results.getByRole('listitem')).toHaveCount(2)
  await expect(results).toContainText('Bearish board, rank 1')

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('ZZZ')
  await expect(results).toContainText('No screened stock matches “ZZZ”')
})

test('the chart: a stock from the board, its candles and levels, and stepping to the next stock', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')
  await page.getByRole('region', { name: 'Bullish board, scrolls sideways' }).getByRole('link', { name: 'E2EUPA' }).click()
  await expect(page).toHaveURL('/screener/chart?symbol=E2EUPA')
  await expect(page.getByRole('heading', { level: 1, name: 'Order Block Chart' })).toBeVisible()

  const detail = page.getByRole('region', { name: /^E2EUPA/ })
  await expect(detail).toContainText(`Session of ${formatDay(seed.day)}, not live`)
  await expect(detail.getByRole('img', { name: /^E2EUPA, 375 one-minute candles/ })).toBeVisible()
  await expect(detail.locator('svg rect.zone-demand').first()).toBeAttached()
  await expect(detail.getByRole('region', { name: 'Order blocks' }).getByRole('row').nth(1)).toContainText('Demand block')
  await expect(detail.getByRole('region', { name: 'Liquidity' })).toContainText('Previous high')
  await expect(detail.getByRole('region', { name: 'Structure' })).toContainText('Break of structure')

  await page.getByRole('navigation', { name: 'Previous and next stock' }).getByRole('link', { name: 'Next stock: E2EUPB' }).click()
  await expect(page).toHaveURL('/screener/chart?symbol=E2EUPB')
  await expect(page.getByRole('region', { name: /^E2EUPB/ })).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Stock' }).or(page.getByRole('combobox', { name: 'Stock' }))).toHaveValue('E2EUPB')
})

test('the chart says in words why there is nothing to draw', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener/chart')
  await expect(page.getByRole('region', { name: 'No stock chosen' })).toContainText('Type a symbol above')
  await expect(page.getByRole('list', { name: 'On the boards now' })).toContainText('E2EUPA')

  await page.goto('/screener/chart?symbol=NOTASTOCK')
  await expect(page.getByRole('alert').filter({ hasText: 'NOTASTOCK' })).toContainText('NOTASTOCK is not a stock in the F&O universe')

  // On neither board, yet charted: the reason is the score's own.
  await page.goto('/screener/chart?symbol=E2ENOHIST')
  await expect(page.getByRole('region', { name: /^E2ENOHIST/ })).toContainText('insufficient data')
})

test('the overview: breadth, the scatter with the unplotted counted, and sectors', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener/overview')
  await expect(page.getByRole('status', { name: 'Screener notices' })).toContainText('Not live')

  const breadth = page.getByRole('region', { name: 'Breadth' })
  await expect(breadth).toContainText('Advancing')
  const scatter = page.getByRole('region', { name: 'Every stock: move and strength' })
  // E2ENOHIST has no daily ATR or previous close, so no move: counted, not put at zero.
  await expect(scatter.getByRole('img')).toHaveAttribute('aria-label', /^5 stocks plotted .* 1 without a move or a score are not plotted/)
  await expect(scatter).toContainText('Not plotted (no move or no score yet): 1 stock.')
  await expect(scatter.getByRole('link', { name: 'E2EUPA' })).toBeVisible()

  const sectors = page.getByRole('region', { name: 'Sectors table, scrolls sideways' })
  await expect(sectors.getByRole('row', { name: /E2E Fixture Sector One/ })).toContainText('3')
  // Two stocks with data is under the three a sector needs: n/a, not a number.
  await expect(sectors.getByRole('row', { name: /E2E Fixture Sector Two/ })).toContainText('n/a')
})

test('the method page is the method document, tables and all', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener/method')
  await expect(page.getByRole('heading', { level: 2, name: 'Screener method: every formula and constant' })).toBeVisible()
  await expect(page.getByRole('region', { name: /^Table: Input, Where from, Code/ }).getByRole('table')).toBeVisible()
  await expect(page.getByRole('region', { name: /^Table: Name, Value, Meaning/ })).toContainText('SWING_K')
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test('the Screener is in the menu and no view scrolls sideways', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await page.getByRole('button', { name: 'More sections' }).click()
    await page.getByRole('navigation', { name: 'All sections' }).getByRole('link', { name: 'Screener' }).click()
    await expect(page).toHaveURL('/screener')
    await expect(page.getByRole('region', { name: 'Bullish board, scrolls sideways' })).toBeVisible()
    await noSidewaysScroll(page)

    for (const path of ['/screener/chart?symbol=E2EDNA', '/screener/overview', '/screener/method']) {
      await page.goto(path)
      await expect(page.getByRole('complementary', { name: 'Not investment advice' })).toBeVisible()
      await page.waitForLoadState('networkidle')
      await noSidewaysScroll(page)
    }

    const views = page.getByRole('navigation', { name: 'Screener views' })
    // Touch targets of at least 44 px (WCAG 2.5.5 guidance the console follows on mobile).
    expect((await views.getByRole('link', { name: 'Method', exact: true }).boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(44)
  })
})
