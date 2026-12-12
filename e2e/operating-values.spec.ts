import { expect, test } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Settings > Operating values and Settings > NSE holidays, through the real API: an administrator
// changes a value and restores it, sets the live starting capital (asked to confirm), and adds and
// removes a holiday, which the Analysis page's calendar shows at once. Another role reads only.
// Everything changed here is put back afterwards.

test.describe.configure({ mode: 'serial' })

const HOLIDAY = '2027-06-15' // a Tuesday; a test date, not one from NSE's circular
const SESSION_DAY = '2027-06-19' // a Saturday; a test date, not one from any NSE circular

test.afterAll(async () => {
  const token = await tokenFor(E2E_USERS.admin)
  for (const key of ['paper_futures_roll_days', 'live_starting_capital']) {
    await api(token, `/api/v1/settings/operating-values/${key}`, { method: 'DELETE' })
  }
  await api(token, `/api/v1/settings/nse-holidays/${HOLIDAY}`, { method: 'DELETE' })
  await api(token, `/api/v1/settings/nse-special-sessions/${SESSION_DAY}/09:15`, { method: 'DELETE' })
})

const values = (page: import('@playwright/test').Page) => page.getByTestId('operating-values-section')

test('an administrator changes a value, sees it kept, and restores the default', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=operating')

  const row = values(page).getByTestId('opv-paper_futures_roll_days')
  await expect(row).toContainText('3 days')
  await row.getByRole('button', { name: 'Change Roll futures before expiry' }).click()
  const input = row.getByRole('textbox', { name: 'Roll futures before expiry' })
  await input.fill('31')
  await expect(row).toContainText('Must be 0 to 30 days.')
  await expect(row.getByRole('button', { name: 'Save' })).toBeDisabled()
  await input.fill('5')
  await row.getByRole('button', { name: 'Save' }).click()

  await expect(row).toContainText('5 days')
  await expect(row).toContainText(`Set by ${E2E_USERS.admin.email}`)
  await expect(row).toContainText('Default: 3 days.')
  await page.screenshot({ path: 'test-results/operating-values.png', fullPage: true })

  await page.reload()
  await expect(values(page).getByTestId('opv-paper_futures_roll_days')).toContainText('5 days')

  await values(page).getByRole('button', { name: 'Restore the default for Roll futures before expiry' }).click()
  await expect(values(page).getByTestId('opv-paper_futures_roll_days')).not.toContainText('Set by')
  await expect(values(page).getByTestId('opv-paper_futures_roll_days')).toContainText('3 days')
})

test('the live starting capital is confirmed before it is saved', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=operating')

  const row = values(page).getByTestId('opv-live_starting_capital')
  await expect(row).toContainText('Not set')
  await row.getByRole('button', { name: 'Change Live starting capital' }).click()
  await row.getByRole('textbox', { name: 'Live starting capital' }).fill('5,00,000')
  await row.getByRole('button', { name: 'Save' }).click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Live equity will be measured from ₹5,00,000.')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(row).toContainText('₹5,00,000')
})

test('another role reads the values but cannot change them', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings?section=operating')

  await expect(values(page)).toContainText('Read-only — SystemAdministrator role required to change these.')
  await expect(values(page).getByTestId('opv-paper_trading_product')).toContainText('Delivery (CNC)')
  // The Screener hand-off to the strategy agents (phase (f)) is off until an administrator turns it on.
  const handoff = values(page).getByTestId('opv-screener_handoff')
  await expect(handoff).toContainText('Hand Screener setups to the strategy agents')
  await expect(handoff).toContainText('Off')
  await expect(handoff).toContainText('Nothing is traded by this.')
  await expect(handoff).toContainText('Needs an LLM provider (Settings > LLM Providers)')
  await expect(values(page).getByTestId('opv-screener_handoff_top_n')).toContainText('2 stocks')
  // Screener snapshot retention (phase g1): 90 days unless an administrator changes it.
  await expect(values(page).getByTestId('opv-screener_snapshot_keep_days')).toContainText('90 days')
  await expect(values(page).getByRole('button', { name: /^Change / })).toHaveCount(0)
})

test('a holiday added in Settings closes the exchange that day, and can be removed', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=holidays')

  const section = page.getByTestId('nse-holidays-section')
  await section.getByRole('combobox').selectOption('2027')
  await section.getByLabel('Date').fill(HOLIDAY)
  await section.getByLabel('Holiday, as the circular names it').fill('E2E test holiday')
  await section.getByRole('button', { name: 'Add holiday' }).click()

  await expect(section.getByRole('status')).toContainText(`E2E test holiday on ${HOLIDAY} is a holiday now.`)
  const row = section.getByRole('row', { name: new RegExp(HOLIDAY) })
  await expect(row).toContainText('added in Settings')
  await expect(row).toContainText('Exchange shut')
  await expect(section.getByTestId('holidays-warning')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/nse-holidays.png', fullPage: true })

  // The calendar everything else reads has it too.
  const token = await tokenFor(E2E_USERS.admin)
  const calendar = await api<{ holidays: { date: string; source: string }[] }>(token, '/api/v1/market-data/holidays?year=2027')
  expect(calendar.body.holidays.find((h) => h.date === HOLIDAY)?.source).toBe('added in Settings')

  await row.getByRole('button', { name: 'Remove E2E test holiday' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Remove holiday' }).click()
  await expect(section.getByRole('status')).toContainText(`${HOLIDAY} is a trading day again.`)
  await expect(section.getByRole('row', { name: new RegExp(HOLIDAY) })).toHaveCount(0)
})

test('a special session added in Settings is listed, refused on a trading day, and can be removed', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=holidays')

  const section = page.getByTestId('nse-holidays-section')
  await section.getByRole('combobox').selectOption('2027')
  const sessions = section.getByTestId('nse-special-sessions')
  await expect(sessions.getByRole('table', { name: 'Special sessions in 2027' })).toContainText('No special sessions entered for 2027.')
  await expect(sessions).toContainText('the Screener, the paper engine and live trading all run')

  // On a trading day the regular session is open anyway: the server refuses, in words.
  await sessions.getByLabel('Day of the session').fill(HOLIDAY)
  await sessions.getByLabel('Opens (IST)').fill('10:00')
  await sessions.getByLabel('Closes (IST)').fill('11:00')
  await sessions.getByLabel('Session, as the circular names it').fill('E2E DR session')
  await sessions.getByRole('button', { name: 'Add session' }).click()
  await expect(sessions.getByRole('status')).toContainText('is a trading day and the exchange is open from 09:15 to 15:30 anyway')

  await sessions.getByLabel('Day of the session').fill(SESSION_DAY)
  await sessions.getByLabel('Opens (IST)').fill('09:15')
  await sessions.getByLabel('Closes (IST)').fill('10:00')
  await sessions.getByRole('button', { name: 'Add session' }).click()
  await expect(sessions.getByRole('status')).toContainText(`E2E DR session on ${SESSION_DAY}, 09:15 to 10:00 IST, is a special session now.`)
  const row = sessions.getByRole('row', { name: new RegExp(SESSION_DAY) })
  await expect(row).toContainText('Saturday')
  await expect(row).toContainText('09:15–10:00')
  await expect(row).toContainText('Closed')

  // The trading layer's clock is untouched: the market-hours answer does not change.
  const token = await tokenFor(E2E_USERS.admin)
  const calendar = await api<{ special_sessions: { date: string; on_closed_day: boolean }[] }>(token, '/api/v1/market-data/holidays?year=2027')
  expect(calendar.body.special_sessions).toEqual([expect.objectContaining({ date: SESSION_DAY, on_closed_day: true })])

  await row.getByRole('button', { name: `Remove E2E DR session on ${SESSION_DAY}` }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Remove session' }).click()
  await expect(sessions.getByRole('status')).toContainText(`E2E DR session on ${SESSION_DAY} is removed.`)
  await expect(sessions.getByRole('row', { name: new RegExp(SESSION_DAY) })).toHaveCount(0)
})

test('another role reads the special sessions but is offered no form', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings?section=holidays')

  const sessions = page.getByTestId('nse-holidays-section').getByTestId('nse-special-sessions')
  await expect(sessions.getByRole('table', { name: /^Special sessions in / })).toBeVisible()
  await expect(sessions.getByRole('form', { name: 'Add a special session' })).toHaveCount(0)
  await expect(sessions.getByRole('button', { name: /^Remove / })).toHaveCount(0)
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test('the holidays page does not scroll sideways; its tables scroll inside themselves', async ({ page }) => {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings?section=holidays')
    const section = page.getByTestId('nse-holidays-section')
    await expect(section.getByRole('table', { name: /^Trading holidays in / })).toBeVisible()
    await expect(section.getByRole('table', { name: /^Special sessions in / })).toBeVisible()

    // A header's screen-reader-only "Actions" label is positioned absolutely; it used to be laid out
    // against the page and push it 67 px wider than the phone.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow).toBeLessThanOrEqual(0)
  })
})
