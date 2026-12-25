import { expect, test, type Page } from '@playwright/test'
import { formatDay } from '../lib/screener-board'
import { openPage } from './pages'
import { API_BASE_URL, E2E_USERS, login, parseSeedOutput, runSeedScript, tokenFor } from './utils'

// The Screener section against a real backend and frontend. Every role reaches it; each view keeps
// the not-advice notice. backend/scripts/seed_e2e_screener.py leaves one screened session of six
// made-up stocks (symbols starting E2E) in the test database and lake, through the Screener's own
// after-the-close code: a past session's FINAL board, which the API reports as not live and the pages
// must label so. The test backend runs with the minute Screener switched off (its default), so the
// status says that too. The fixture is removed again after the file.

const VIEWS = [
  { link: 'Boards', path: '/markets' },
  { link: 'Stock', path: '/markets/stock' },
  { link: 'Overview', path: '/markets/overview' },
  { link: 'How it works', path: '/markets/method' },
]
const SEED_ENV = { TRADINGOS_E2E_SEED: '1' }

let seed: Record<string, string>

test.beforeAll(() => {
  seed = parseSeedOutput(runSeedScript('seed_e2e_screener.py', [], SEED_ENV))
  expect(seed.bullish).toBe('E2EUPA,E2EUPB')
  expect(seed.bearish).toBe('E2EDNA,E2EDNB')
})

/** Journal entries and watches of the fixture's stocks, removed through the API (each removal is
 * audited, as any other). */
async function removeJournalResidue() {
  const headers = { Authorization: `Bearer ${await tokenFor(E2E_USERS.pm)}` }
  for (const symbol of ['E2EUPA', 'E2EUPB']) {
    const res = await fetch(`${API_BASE_URL}/api/v1/screener/journal?symbol=${symbol}`, { headers })
    for (const entry of (await res.json()) as { id: string }[]) {
      await fetch(`${API_BASE_URL}/api/v1/screener/journal/${entry.id}`, { method: 'DELETE', headers })
    }
    await fetch(`${API_BASE_URL}/api/v1/screener/watchlist/${symbol}`, { method: 'DELETE', headers })
  }
}

test.afterAll(async () => {
  await removeJournalResidue()
  runSeedScript('seed_e2e_screener.py', ['--remove'], SEED_ENV)
})

async function noSidewaysScroll(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(0)
}

for (const [name, user] of Object.entries(E2E_USERS)) {
  test(`the ${name} role opens the Screener from the navigation`, async ({ page }) => {
    await login(page, user)
    await openPage(page, '/markets')
    await expect(page.getByRole('heading', { level: 1, name: 'Boards' })).toBeVisible()
  })
}

test('every view keeps the not-advice notice', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets')
  const views = page.getByRole('navigation', { name: 'Pages in this section' })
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
  await page.goto('/markets')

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
  await page.goto('/markets')
  const finder = page.getByRole('region', { name: 'Find a stock' })
  await expect(finder).toContainText('3 stocks are on neither board this minute.')
  await expect(finder.getByRole('list', { name: 'Why stocks are on neither board' })).toContainText(/insufficient data\s*1/)

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('chop')
  const results = finder.getByRole('list', { name: 'Matching stocks' })
  await expect(results).toContainText('E2ECHOP')
  await expect(results).toContainText('On neither board: no clear direction')

  // Phase g2 (T1): a stock with a direction but an efficiency ratio under 0.30 is "choppy".
  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('wave')
  await expect(results).toContainText('E2EWAVE')
  await expect(results).toContainText('On neither board: choppy')
  await expect(finder.getByRole('list', { name: 'Why stocks are on neither board' })).toContainText(/choppy\s*1/)

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('e2edn')
  await expect(results.getByRole('listitem')).toHaveCount(2)
  await expect(results).toContainText('Bearish board, rank 1')

  await finder.getByRole('searchbox', { name: 'Symbol' }).fill('ZZZ')
  await expect(results).toContainText('No screened stock matches “ZZZ”')
})

test('the chart: a stock from the board, its candles and levels, and stepping to the next stock', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets')
  await page.getByRole('region', { name: 'Bullish board, scrolls sideways' }).getByRole('link', { name: 'E2EUPA' }).click()
  await expect(page).toHaveURL('/markets/stock?symbol=E2EUPA')
  await expect(page.getByRole('heading', { level: 1, name: 'E2EUPA' })).toBeVisible()

  const chart = page.getByRole('region', { name: `Session of ${formatDay(seed.day)}, not live` })
  await expect(chart.getByRole('img', { name: /^E2EUPA, 375 one-minute candles/ })).toBeVisible()
  await expect(chart.locator('svg rect.zone-demand').first()).toBeAttached()
  // Each kind of level can be taken off the drawing.
  await chart.getByRole('button', { name: 'Order blocks' }).click()
  await expect(chart.locator('svg rect.zone-demand')).toHaveCount(0)

  const levels = page.getByRole('region', { name: 'More on E2EUPA' })
  await expect(levels.getByRole('region', { name: 'Order blocks' }).getByRole('row').nth(1)).toContainText('Demand')
  await expect(levels.getByRole('region', { name: 'Liquidity' })).toContainText('Previous high')
  await expect(levels.getByRole('region', { name: 'Structure' })).toContainText('Break of structure')

  await page.getByRole('navigation', { name: 'Previous and next stock' }).getByRole('link', { name: 'Next stock: E2EUPB' }).click()
  await expect(page).toHaveURL('/markets/stock?symbol=E2EUPB')
  await expect(page.getByRole('heading', { level: 1, name: 'E2EUPB' })).toBeVisible()
})

test('a stock is found by typing part of its symbol, with the keyboard alone, and its part stays open', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets/stock?symbol=E2EUPA&view=results')
  const search = page.getByRole('combobox', { name: 'Find a stock' })
  await search.fill('e2eup')
  await expect(page.getByRole('listbox', { name: 'Stocks found' }).getByRole('option', { name: /Fixture/i })).toHaveCount(2)
  await search.press('ArrowDown')
  await search.press('Enter')
  await expect(page).toHaveURL('/markets/stock?symbol=E2EUPB&view=results')
  await expect(page.getByRole('tab', { name: 'Results' })).toHaveAttribute('aria-selected', 'true')

  // One on no list can still be opened; the page then says what it lacks.
  await search.fill('zznotlisted')
  await page.getByRole('option', { name: /ZZNOTLISTED/ }).click()
  await expect(page).toHaveURL('/markets/stock?symbol=ZZNOTLISTED&view=results')
})

test('the chart says in words why there is nothing to draw', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets/stock')
  await expect(page.getByRole('region', { name: 'Choose a stock' })).toContainText('Type a name or a symbol above')
  await expect(page.getByRole('group', { name: 'On the boards now' })).toContainText('E2EUPA')

  await page.goto('/markets/stock?symbol=NOTASTOCK')
  await expect(page.getByRole('alert').filter({ hasText: 'NOTASTOCK' })).toContainText('NOTASTOCK is not a stock in the F&O universe')

  // On neither board, yet charted: the reason is the score's own.
  await page.goto('/markets/stock?symbol=E2ENOHIST')
  await expect(page.getByLabel('E2ENOHIST now')).toContainText('insufficient data')
})

test('the overview: breadth, the scatter with the unplotted counted, and sectors', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets/overview')
  await expect(page.getByRole('status', { name: 'Screener notices' })).toContainText('Not live')

  const breadth = page.getByRole('region', { name: 'Breadth' })
  await expect(breadth).toContainText('Advancing')
  const scatter = page.getByRole('region', { name: 'Every stock: move and strength' })
  // E2ENOHIST has no daily ATR or previous close, so no move: counted, not put at zero.
  await expect(scatter.getByRole('img')).toHaveAttribute('aria-label', /^6 stocks plotted .* 1 without a move or a score are not plotted/)
  await expect(scatter).toContainText('Not plotted (no move or no score yet): 1 stock.')
  await expect(scatter.getByRole('link', { name: 'E2EUPA' })).toBeVisible()

  const sectors = page.getByRole('region', { name: 'Sectors table, scrolls sideways' })
  await expect(sectors.getByRole('row', { name: /E2E Fixture Sector One/ })).toContainText('3')
  // Two stocks with data is under the three a sector needs: n/a, not a number.
  await expect(sectors.getByRole('row', { name: /E2E Fixture Sector Two/ })).toContainText('n/a')
})

test('the method page is the method document, tables and all', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets/method')
  await expect(page.getByRole('heading', { level: 2, name: 'Screener method: every formula and constant' })).toBeVisible()
  await expect(page.getByRole('region', { name: /^Table: Input, Where from, Code/ }).getByRole('table')).toBeVisible()
  await expect(page.getByRole('region', { name: /^Table: Name, Value, Meaning/ })).toContainText('SWING_K')
  // Phase (f): the optional hand-off, off by default, and what it never does.
  await expect(page.getByRole('heading', { level: 3, name: '8. Hand-off to the strategy agents (optional)' })).toBeVisible()
  await expect(page.getByText('The hand-off never places an order.')).toBeVisible()
  // Phase g2 (P3): the alert rules, on the page as well as in the code.
  await expect(page.getByRole('heading', { level: 3, name: '9. Alerts (optional)' })).toBeVisible()
  await expect(page.getByText(/At most `?screener_alert_hourly_cap`? alerts \(default 12\)/)).toBeVisible()

  // Phase g4 (V1): how the method is validated, and where the results are written.
  await expect(page.getByRole('heading', { level: 3, name: '10. Validation' })).toBeVisible()
  await expect(page.getByRole('region', { name: /^Table: Measure, Definition/ })).toContainText('Rank IC')
})

test('the method page shows each kept session\'s feed check, and says why the fixture has none', async ({ page }) => {
  // Phase g7: the bar_check kept with each session. The fixture session was built after the close with
  // no in-session samples, so there was nothing to compare: the row says so instead of showing numbers.
  await login(page, E2E_USERS.auditor)
  await page.goto('/markets/method')
  const panel = page.getByRole('region', { name: 'Feed quality', exact: true })
  const row = panel.getByRole('row', { name: new RegExp(formatDay(seed.day)) })
  await expect(row).toContainText('No samples')
  await expect(row).toContainText('No minute was both sampled and in the official candles.')
  await expect(panel.getByRole('region', { name: 'Feed quality by session, scrolls sideways' })).toBeVisible()
})

test('the journal: add a trade linked to the board, close it, see its charges and net on the calendar, remove it', async ({ page }) => {
  await removeJournalResidue()
  await login(page, E2E_USERS.pm)
  await page.goto('/trades/mine')
  await page.getByRole('button', { name: 'Write down a trade' }).click()
  const form = page.getByRole('region', { name: 'Write down a trade' })

  // Nothing filled in: each problem is named on its field, and nothing is sent.
  await form.getByRole('textbox', { name: 'Quantity' }).fill('')
  await form.getByRole('button', { name: 'Add to journal' }).click()
  await expect(form.getByRole('textbox', { name: 'Symbol' })).toHaveAttribute('aria-invalid', 'true')
  await expect(form).toContainText('Enter the symbol.')

  // After the fixture session's close: linked to its final board, where E2EUPA ranked first.
  await form.getByRole('textbox', { name: 'Symbol' }).fill('e2eupa')
  await form.getByRole('textbox', { name: 'Quantity' }).fill('40')
  await form.getByLabel('Entry time (IST)').fill(`${seed.day}T15:45`)
  await form.getByRole('textbox', { name: 'Entry price (₹)' }).fill('101.5')
  await form.getByRole('textbox', { name: 'Tags' }).fill('Fixture, final board')
  await form.getByRole('button', { name: 'Add to journal' }).click()
  await expect(form.getByRole('status')).toContainText('Saved: long 40 E2EUPA. Bullish board, rank 1')

  const entries = page.getByRole('region', { name: 'Journal entries' })
  const row = entries.getByRole('row').filter({ hasText: 'E2EUPA' })
  await expect(row).toContainText('Open')
  // The session's final board: its time is the close's minute.
  await expect(row).toContainText(/Bullish board, rank 1, score \d+ \(final board of 3:3\d PM\)/)
  await expect(row).toContainText('fixture, final-board')
  await expect(row).toContainText('Cash market (shares)')

  // Edit: close it at a gain the same evening.
  await row.getByRole('button', { name: /^Edit long 40 E2EUPA/ }).click()
  const edit = page.getByRole('region', { name: 'Edit the trade in E2EUPA' })
  await edit.getByLabel('Exit time (IST)').fill(`${seed.day}T15:55`)
  await edit.getByRole('textbox', { name: 'Exit price (₹)' }).fill('103')
  await edit.getByRole('button', { name: 'Save changes' }).click()
  await expect(edit).toHaveCount(0)
  await expect(row).toContainText('+₹60.00')
  // Charges estimated from the cost model (cash, intraday: in and out the same IST day), and the net.
  await expect(row).toContainText('₹4.35 estimated (cash, intraday)')
  await expect(row).toContainText('+₹55.65')

  // The calendar of the fixture's month has it on its day.
  const calendar = page.getByRole('region', { name: 'P&L calendar' })
  const month = seed.day.slice(0, 7)
  const label = new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', month: 'long', year: 'numeric' }).format(new Date(`${month}-01T00:00:00Z`))
  for (let i = 0; i < 2 && !(await calendar.getByText(label, { exact: true }).first().isVisible()); i += 1) {
    await calendar.getByRole('button', { name: /^Previous month/ }).click()
  }
  await expect(calendar.getByRole('status', { name: `${label} summary` })).toContainText('Gross +₹60.00; net +₹55.65 after charges.')
  await expect(calendar.getByRole('cell', { name: new RegExp(`^${Number(seed.day.slice(8))}\\s*\\+₹60\\.00\\s*net \\+₹55\\.65`) })).toBeVisible()

  // The contract note's charges replace the estimate.
  await row.getByRole('button', { name: /^Edit long 40 E2EUPA/ }).click()
  await page.getByRole('region', { name: 'Edit the trade in E2EUPA' }).getByRole('textbox', { name: 'Actual charges (₹)' }).fill('5')
  await page.getByRole('region', { name: 'Edit the trade in E2EUPA' }).getByRole('button', { name: 'Save changes' }).click()
  await expect(row).toContainText('₹5.00 from the contract note')
  await expect(row).toContainText('+₹55.00')
  await expect(calendar.getByRole('status', { name: `${label} summary` })).toContainText('net +₹55.00 after charges.')

  // Remove, after a confirmation.
  await row.getByRole('button', { name: /^Remove long 40 E2EUPA/ }).click()
  await row.getByRole('button', { name: /^Yes, remove long 40 E2EUPA/ }).click()
  await expect(entries.getByRole('row').filter({ hasText: 'E2EUPA' })).toHaveCount(0)
})

test('the auditor reads the journal and cannot change it; watching is for the writers', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/trades/mine')
  await expect(page.getByRole('note')).toContainText('Your role reads the journal')
  await expect(page.getByRole('button', { name: 'Write down a trade' })).toHaveCount(0)

  await page.goto('/markets/stock?symbol=E2EUPB')
  await expect(page.getByRole('region', { name: 'Watchlist' })).toContainText('E2EUPB is not watched')
  await expect(page.getByRole('switch', { name: 'Watch E2EUPB' })).toHaveCount(0)
})

test('watching a stock from its chart', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/markets/stock?symbol=E2EUPB')
  const panel = page.getByRole('region', { name: 'Watchlist' })
  const watch = panel.getByRole('switch', { name: 'Watch E2EUPB' })
  await expect(watch).toHaveAttribute('aria-checked', 'false')
  await watch.click()
  await expect(watch).toHaveAttribute('aria-checked', 'true')
  await expect(panel).toContainText('An alert is sent when its price reaches one of its order blocks')
  await watch.click()
  await expect(watch).toHaveAttribute('aria-checked', 'false')
  await expect(panel).toContainText('E2EUPB is not watched')
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test('the Screener is in the navigation and no view scrolls sideways', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await openPage(page, '/markets')
    await expect(page.getByRole('region', { name: 'Bullish board, scrolls sideways' })).toBeVisible()
    await noSidewaysScroll(page)

    for (const path of ['/markets/stock?symbol=E2EDNA', '/markets/overview', '/trades/mine', '/markets/method']) {
      await page.goto(path)
      await expect(page.getByRole('complementary', { name: 'Not investment advice' })).toBeVisible()
      await page.waitForLoadState('networkidle')
      await noSidewaysScroll(page)
    }

    const views = page.getByRole('navigation', { name: 'Pages in this section' })
    // Touch targets of at least 44 px (WCAG 2.5.5 guidance the console follows on mobile).
    expect((await views.getByRole('link', { name: 'How it works', exact: true }).boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(44)
  })
})
