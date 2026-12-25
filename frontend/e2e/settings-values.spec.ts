import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// The settings themselves, through the real API: a number is saved when it is entered and never while it
// is half typed, a choice at the click, each can be undone or put back, and what risks money asks first.
// Another role reads only. Everything changed here is put back afterwards.

test.describe.configure({ mode: 'serial' })

const CHANGED = ['paper_options_min_days_to_expiry', 'live_starting_capital', 'orchestrator_instrument', 'orchestrator']

test.afterAll(async () => {
  const token = await tokenFor(E2E_USERS.admin)
  for (const key of CHANGED) await api(token, `/api/v1/settings/operating-values/${key}`, { method: 'DELETE' })
})

type Values = { values: { key: string; value: string | number | null; updated_by: string | null }[] }
async function saved(key: string) {
  const { body } = await api<Values>(await tokenFor(E2E_USERS.admin), '/api/v1/settings/operating-values')
  return body.values.find((v) => v.key === key)!.value
}

const row = (page: Page, key: string) => page.getByTestId(`opv-${key}`)
const showAdvanced = (page: Page) => page.getByRole('button', { name: 'Show the advanced settings' }).click()

test('a number is saved when it is entered, says who set it, and goes back to the app’s own', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings')
  await showAdvanced(page)

  const days = row(page, 'paper_options_min_days_to_expiry')
  const box = days.getByRole('textbox')
  await expect(box).toHaveValue('3')
  await box.fill('61')
  await expect(days).toContainText('60')
  await expect(box).toHaveAttribute('aria-invalid', 'true')
  await expect(days.getByRole('button', { name: 'Save' })).toBeDisabled()

  // Typed but not entered: leaving the box saves nothing, and Cancel puts the number back.
  await box.fill('5')
  await box.blur()
  expect(await saved('paper_options_min_days_to_expiry')).toBe(3)
  await days.getByRole('button', { name: 'Cancel' }).click()
  await expect(box).toHaveValue('3')

  await box.fill('5')
  await box.press('Enter')
  await expect(days.getByRole('status')).toContainText('Saved.')
  expect(await saved('paper_options_min_days_to_expiry')).toBe(5)
  await page.screenshot({ path: 'test-results/settings-trading-desk.png', fullPage: true })

  await page.reload()
  await showAdvanced(page)
  await expect(box).toHaveValue('5')
  await days.getByRole('button', { name: /^More about / }).click()
  await expect(days).toContainText(`Changed by ${E2E_USERS.admin.email}`)
  await days.getByRole('button', { name: 'Go back to 3 days' }).click()
  await expect(box).toHaveValue('3')
  await expect(days).toContainText('This is the app’s own value')
})

test('a choice saves at the click, and one click undoes it', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings')

  const instrument = row(page, 'orchestrator_instrument')
  const before = String(await saved('orchestrator_instrument'))
  await expect(instrument.getByRole('button', { name: 'Shares' })).toBeVisible()
  const other = before === 'options' ? { label: 'Shares', value: 'cash' } : { label: 'Options', value: 'options' }
  await instrument.getByRole('button', { name: other.label }).click()
  await expect(instrument.getByRole('button', { name: other.label })).toHaveAttribute('aria-pressed', 'true')
  await expect.poll(() => saved('orchestrator_instrument')).toBe(other.value)

  await instrument.getByRole('button', { name: 'Undo' }).click()
  await expect.poll(() => saved('orchestrator_instrument')).toBe(before)
})

test('the live starting capital is confirmed before it is saved', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings')

  const capital = row(page, 'live_starting_capital')
  await expect(capital.getByRole('textbox')).toHaveValue('')
  await capital.getByRole('textbox').fill('5,00,000')
  await capital.getByRole('button', { name: 'Save' }).click()

  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Live equity will be measured from ₹5,00,000.')
  expect(await saved('live_starting_capital')).toBeNull()
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(capital.getByRole('textbox')).toHaveValue('5,00,000')
  expect(await saved('live_starting_capital')).toBe(500_000)
})

test('turning the trading day off says what stops, and cancelling leaves it on', async ({ page }) => {
  await api(await tokenFor(E2E_USERS.admin), '/api/v1/settings/operating-values/orchestrator', { method: 'PUT', body: { value: 'on' } })
  await login(page, E2E_USERS.admin)
  await page.goto('/settings')

  const day = row(page, 'orchestrator').getByRole('switch')
  await expect(day).toBeChecked()
  await day.click()
  const dialog = page.getByRole('dialog', { name: 'Turn the trading day off' })
  await expect(dialog).toContainText('nothing closes an open trade')
  await dialog.getByRole('button', { name: 'Cancel' }).click()

  await expect(day).toBeChecked()
  expect(await saved('orchestrator')).toBe('on')
})

test('another role reads the settings but cannot change them', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings')
  await expect(page.getByText('Only an administrator can change what is set here.')).toBeVisible()
  await expect(row(page, 'orchestrator').getByRole('switch')).toBeDisabled()
  await expect(row(page, 'live_starting_capital').getByRole('textbox')).toBeDisabled()
  await expect(row(page, 'orchestrator_instrument').getByRole('button', { name: 'Futures' })).toBeDisabled()

  await page.goto('/settings/screener')
  // Snapshots are kept 90 days unless an administrator changes it.
  await expect(row(page, 'screener_snapshot_keep_days').getByRole('textbox')).toHaveValue('90')
  await expect(row(page, 'screener_snapshot_keep_days').getByRole('textbox')).toBeDisabled()
})
