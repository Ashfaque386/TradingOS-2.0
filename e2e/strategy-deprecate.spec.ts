import { test, expect } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Retiring a strategy (2026-12-03): the Lifecycle tab's last step, a confirmation that needs a
// reason and the typed word, and afterwards the strategy reads as retired with no way to act on it.
// The rules themselves (refused while a subscription is on, cannot be traded again) are
// backend/tests/test_strategy_retirement.py.

async function newStrategy(name: string): Promise<string> {
  const token = await tokenFor(E2E_USERS.pm)
  const created = await api<{ id: string }>(token, '/api/v1/strategies', {
    method: 'POST',
    body: { name, objective: 'Buy DEMOSTOCK on a bullish SMA crossover', instrument_class: 'equity' },
  })
  expect(created.status).toBe(201)
  return created.body.id
}

test('an operator retires a strategy from its Lifecycle tab', async ({ page }) => {
  const name = `E2E Retire ${Date.now()}`
  const id = await newStrategy(name)

  await login(page, E2E_USERS.pm)
  await page.goto(`/strategies/${id}?tab=Lifecycle`)
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()

  await page.getByRole('button', { name: 'Deprecate…' }).click()
  const dialog = page.getByRole('dialog', { name: `Deprecate ${name}` })
  const confirm = dialog.getByRole('button', { name: 'Deprecate', exact: true })
  await expect(confirm).toBeDisabled()
  await dialog.getByLabel('Reason').fill('E2E: retired from the browser')
  await expect(confirm).toBeDisabled() // the word is not typed yet
  await dialog.getByLabel('Type deprecate to confirm').fill('deprecate')
  await confirm.click()

  await expect(dialog).not.toBeVisible()
  await expect(page.getByText('Current stage: Deprecated')).toBeVisible()
  await expect(page.getByText(/Retired: it cannot be traded again/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Deprecate…' })).toHaveCount(0)

  const strategy = await api<{ status: string }>(await tokenFor(E2E_USERS.pm), `/api/v1/strategies/${id}`)
  expect(strategy.body.status).toBe('Deprecated')
})

test('the auditor is not offered the step', async ({ page }) => {
  const name = `E2E Retire RO ${Date.now()}`
  const id = await newStrategy(name)

  await login(page, E2E_USERS.auditor)
  await page.goto(`/strategies/${id}?tab=Lifecycle`)
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()
  await expect(page.getByText('Your role has read-only access to lifecycle actions.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Deprecate…' })).toHaveCount(0)
})
