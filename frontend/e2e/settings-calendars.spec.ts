import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Settings > NSE calendar and Settings > Economic calendar, through the real API: a date a person adds,
// changes or takes out counts everywhere at once. This backend never calls NSE, RBI or MOSPI, so what the
// daily check finds is tested on their saved answers in the backend's own tests, and "Check now" is only
// looked at here. Everything added is removed afterwards.

test.describe.configure({ mode: 'serial' })

const HOLIDAY = '2027-06-15' // a Tuesday; a test date, not one from NSE's circular
const SESSION_DAY = '2027-06-19' // a Saturday; a test date, not one from any NSE circular
const TITLE = 'E2E test date: MPC decision'

function inDays(days: number): string {
  return new Date(Date.now() + days * 86_400_000).toISOString().slice(0, 10)
}

test.afterAll(async () => {
  const token = await tokenFor(E2E_USERS.admin)
  await api(token, `/api/v1/settings/nse-holidays/${HOLIDAY}`, { method: 'DELETE' })
  await api(token, `/api/v1/settings/nse-special-sessions/${SESSION_DAY}/09:15`, { method: 'DELETE' })
  const { body } = await api<{ events: { id: string; title: string }[] }>(token, '/api/v1/market-data/macro')
  for (const e of body.events.filter((event) => event.title.startsWith(TITLE))) {
    await api(token, `/api/v1/settings/macro-events/${e.id}`, { method: 'DELETE' })
  }
})

const holiday = (page: Page, day: string) => page.locator(`[data-testid="nse-holidays"] li[data-date="${day}"]`)
const calendarOf = async (year: number) =>
  (await api<{ holidays: { date: string; name: string; origin: string }[]; special_sessions: { date: string; on_closed_day: boolean }[] }>(await tokenFor(E2E_USERS.admin), `/api/v1/market-data/holidays?year=${year}`)).body

test('a holiday added here shuts the exchange that day, can be renamed, and can be taken out', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/nse-calendar')
  await page.getByRole('combobox', { name: 'Year' }).selectOption('2027')

  await page.getByRole('button', { name: 'Add a date' }).click()
  const adding = page.getByRole('dialog', { name: 'Add a holiday' })
  await adding.getByRole('button', { name: 'Add it' }).click()
  await expect(adding.getByRole('alert')).toHaveText('Pick the date.')
  await adding.getByLabel('Date').fill(HOLIDAY)
  await adding.getByLabel('Holiday').fill('E2E test holiday')
  await adding.getByRole('button', { name: 'Add it' }).click()

  await expect(adding).toHaveCount(0)
  await expect(holiday(page, HOLIDAY)).toContainText('E2E test holiday')
  await expect(holiday(page, HOLIDAY)).toContainText('Tue 15 Jun')
  await expect(holiday(page, HOLIDAY)).toContainText('Added by hand')
  await expect(page.getByTestId('holidays-warning')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/settings-nse-calendar.png', fullPage: true })
  // The calendar everything else reads has it too.
  expect((await calendarOf(2027)).holidays.find((h) => h.date === HOLIDAY)?.origin).toBe('settings')

  await holiday(page, HOLIDAY).getByRole('button', { name: 'Change E2E test holiday' }).click()
  const changing = page.getByRole('dialog', { name: 'Change E2E test holiday' })
  await expect(changing.getByLabel('Date')).toHaveValue(HOLIDAY)
  await changing.getByLabel('Holiday').fill('E2E renamed holiday')
  await changing.getByRole('button', { name: 'Save' }).click()
  await expect(holiday(page, HOLIDAY)).toContainText('E2E renamed holiday')

  await holiday(page, HOLIDAY).getByRole('button', { name: 'Take out E2E renamed holiday' }).click()
  const removing = page.getByRole('dialog', { name: 'Take out E2E renamed holiday?' })
  await expect(removing).toContainText('becomes a trading day')
  await removing.getByRole('button', { name: 'Take it out' }).click()
  await expect(holiday(page, HOLIDAY)).toHaveCount(0)
  expect((await calendarOf(2027)).holidays.some((h) => h.date === HOLIDAY)).toBe(false)
})

test('a holiday from the calendar file can be taken out and put back', async ({ page }) => {
  const day = '2026-01-26'
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/nse-calendar')
  await page.getByRole('combobox', { name: 'Year' }).selectOption('2026')
  const file = (await calendarOf(2026)).holidays.find((h) => h.origin !== 'built_in' && h.date !== day)!
  try {
    // One that falls on the same day every year is not for changing.
    await expect(holiday(page, day)).toBeVisible()
    await expect(holiday(page, day).getByRole('button')).toHaveCount(0)

    await holiday(page, file.date).getByRole('button', { name: /^Take out / }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Take it out' }).click()
    const out = page.getByTestId('nse-left-out')
    await expect(out).toContainText(file.name)
    await expect(out).toContainText(`taken out by ${E2E_USERS.admin.email}`)
    await expect(holiday(page, file.date)).toHaveCount(0)

    await out.getByRole('button', { name: /^Put back / }).click()
    await expect(holiday(page, file.date)).toBeVisible()
    await expect(out).toHaveCount(0)
  } finally {
    if (!(await calendarOf(2026)).holidays.some((h) => h.date === file.date)) {
      await api(await tokenFor(E2E_USERS.admin), '/api/v1/settings/nse-holidays', { method: 'POST', body: { date: file.date, name: file.name } })
    }
  }
})

test('a special session is refused on a trading day, listed on a closed one, and can be taken out', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/nse-calendar')
  await page.getByRole('combobox', { name: 'Year' }).selectOption('2027')

  await page.getByRole('button', { name: 'Add a session' }).click()
  const dialog = page.getByRole('dialog', { name: 'Add a special session' })
  // On a trading day the regular session is open anyway: the server refuses, in words.
  await dialog.getByLabel('Date').fill(HOLIDAY)
  await dialog.getByLabel('Opens').fill('10:00')
  await dialog.getByLabel('Closes').fill('11:00')
  await dialog.getByLabel('Session').fill('E2E DR session')
  await dialog.getByRole('button', { name: 'Add it' }).click()
  await expect(dialog.getByRole('alert')).toContainText('is a trading day and the exchange is open from 09:15 to 15:30 anyway')

  await dialog.getByLabel('Date').fill(SESSION_DAY)
  await dialog.getByLabel('Opens').fill('09:15')
  await dialog.getByLabel('Closes').fill('10:00')
  await dialog.getByRole('button', { name: 'Add it' }).click()
  await expect(dialog).toHaveCount(0)
  const session = page.getByTestId('nse-special-sessions').getByRole('listitem').filter({ hasText: 'E2E DR session' })
  await expect(session).toContainText('Sat 19 Jun, 09:15 to 10:00')
  expect((await calendarOf(2027)).special_sessions).toEqual([expect.objectContaining({ date: SESSION_DAY, on_closed_day: true })])

  await session.getByRole('button', { name: /^Take out E2E DR session/ }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Take it out' }).click()
  await expect(session).toHaveCount(0)
})

test('an economic date added here is on System > Data too, can be moved, and can be taken out', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/economic-calendar')
  await page.getByRole('button', { name: 'Add a date' }).click()
  const adding = page.getByRole('dialog', { name: 'Add a date' })
  await adding.getByLabel('Date').fill(inDays(40))
  await adding.getByLabel('What it is').selectOption('rbi_policy')
  await adding.getByLabel('In words').fill(TITLE)
  await adding.getByRole('button', { name: 'Add it' }).click()
  const date = page.getByTestId('macro-dates').getByRole('listitem').filter({ hasText: TITLE })
  await expect(date).toContainText('Added by hand')
  await page.screenshot({ path: 'test-results/settings-economic-calendar.png', fullPage: true })

  await page.goto('/system/data?tab=macro')
  const tab = page.getByTestId('macro-tab')
  await expect(tab.getByRole('table', { name: 'Upcoming macro dates' })).toContainText(TITLE)
  await expect(tab).toContainText('Macro data: not fetched yet.')

  await page.goto('/settings/economic-calendar')
  await date.getByRole('button', { name: `Change ${TITLE}` }).click()
  const changing = page.getByRole('dialog', { name: 'Change this date' })
  await changing.getByLabel('In words').fill(`${TITLE}, moved`)
  await changing.getByLabel('Date').fill(inDays(41))
  await changing.getByRole('button', { name: 'Save' }).click()
  await expect(date).toContainText('moved')

  await date.getByRole('button', { name: /^Take out / }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Take it out' }).click()
  await expect(date).toHaveCount(0)
})

test('another role reads both calendars but is offered nothing to change', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  for (const address of ['/settings/nse-calendar', '/settings/economic-calendar']) {
    await page.goto(address)
    await expect(page.getByTestId(address.includes('nse') ? 'nse-status' : 'macro-status')).toBeVisible()
    await expect(page.getByRole('main').getByRole('button', { name: /^(Add |Change |Take out |Put back |Check now)/ })).toHaveCount(0)
  }
})
