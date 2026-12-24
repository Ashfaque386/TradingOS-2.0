import { expect, test } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Gap G28 in the console: Settings > Macro calendar (an administrator adds an upcoming date, which
// Market Analysis > Macro then shows, and removes it), and Market Analysis > Fundamentals saying
// plainly that nothing has been fetched (this test backend never calls NSE, MOSPI or RBI).
// Everything added here is removed afterwards.

test.describe.configure({ mode: 'serial' })

const TITLE = 'E2E test date: MPC decision'

test.afterAll(async () => {
  const token = await tokenFor(E2E_USERS.admin)
  const { body } = await api<{ events: { id: string; title: string; source: string }[] }>(token, '/api/v1/market-data/macro')
  for (const e of body.events.filter((e) => e.title === TITLE && e.source === 'settings')) {
    await api(token, `/api/v1/settings/macro-events/${e.id}`, { method: 'DELETE' })
  }
})

function inDays(days: number): string {
  const d = new Date(Date.now() + days * 86_400_000)
  return d.toISOString().slice(0, 10)
}

test('an administrator adds an upcoming macro date, Market Analysis shows it, and it is removed', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=macro')

  const section = page.getByTestId('macro-calendar-section')
  await expect(section.getByRole('heading', { name: 'Macro calendar' })).toBeVisible()
  const form = section.getByRole('form', { name: 'Add a macro date' })
  await form.getByLabel('Date').fill(inDays(40))
  await form.getByLabel('What').selectOption('rbi_policy')
  await form.getByLabel('Detail').fill(TITLE)
  await form.getByRole('button', { name: 'Add date' }).click()
  await expect(section.getByRole('status')).toContainText('RBI policy decision on')
  await expect(section.getByRole('table', { name: 'Upcoming macro dates' })).toContainText(TITLE)
  await page.screenshot({ path: 'test-results/macro-calendar.png', fullPage: true })

  await page.goto('/markets/analysis?tab=macro')
  const tab = page.getByTestId('macro-tab')
  await expect(tab.getByRole('table', { name: 'Upcoming macro dates' })).toContainText(TITLE)
  await expect(tab).toContainText(`Settings (${E2E_USERS.admin.email})`)
  await expect(tab).toContainText('Macro data: not fetched yet.')

  await page.goto('/settings?section=macro')
  await section.getByRole('button', { name: `Remove ${TITLE}` }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Remove date' }).click()
  await expect(section.getByRole('status')).toContainText('is removed')
  await expect(section.getByRole('table', { name: 'Upcoming macro dates' })).not.toContainText(TITLE)
})

test('another role reads the calendar but cannot change it', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/settings?section=macro')

  const section = page.getByTestId('macro-calendar-section')
  await expect(section).toContainText('Read-only')
  await expect(section.getByRole('form', { name: 'Add a macro date' })).toHaveCount(0)
})

test('the Fundamentals tab says what has been fetched and where it comes from', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/markets/analysis?tab=fundamentals')

  const tab = page.getByTestId('fundamentals-tab')
  await expect(tab.getByTestId('fundamentals-fetch')).toContainText('Company results: not fetched yet.')
  await expect(tab.getByTestId('fundamentals-fetch')).toContainText('integrated filing on NSE')
  await page.screenshot({ path: 'test-results/fundamentals-tab.png', fullPage: true })
})
