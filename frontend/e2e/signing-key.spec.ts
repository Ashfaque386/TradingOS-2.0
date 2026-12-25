import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Settings > Security: the key that signs every sign-in. The page says where the key came from and
// whether it can be trusted, never the key itself, and makes a new one. A deployment started with defaults
// used to be seeded with the public placeholder `change-me-in-production`, which made every sign-in
// forgeable; the backend now refuses to seed that, and this is how an administrator replaces a weak key
// that is already stored.
//
// Making a new key signs everyone out, by design. Every other spec logs in afresh, so it can sit mid-suite.

const panel = (page: import('@playwright/test').Page) => page.getByRole('region', { name: 'Signing key' })

test('an administrator sees the key is strong, and the key itself is never on the page', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/security')

  await expect(panel(page).getByText('It is strong.')).toBeVisible()
  // The suite's backend is started with this value as its environment key.
  await expect(page.locator('body')).not.toContainText('dev-only-secret-do-not-use-in-production')
})

test('anyone else is told who can see it, and is offered no button', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings/security')

  await expect(panel(page)).toContainText('Only an administrator can see and change this.')
  await expect(panel(page).getByRole('button')).toHaveCount(0)
})

test('making a new key asks first, signs everyone out, and a new sign-in works', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/security')

  // Backing out changes nothing.
  await panel(page).getByRole('button', { name: 'Make a new key' }).click()
  const dialog = page.getByRole('dialog', { name: 'Make a new signing key' })
  await expect(dialog).toContainText('signs everyone out')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(panel(page).getByText('It is strong.')).toBeVisible()

  await panel(page).getByRole('button', { name: 'Make a new key' }).click()
  await dialog.getByRole('button', { name: 'Make it and sign everyone out' }).click()
  await expect(panel(page).getByRole('status')).toContainText('There is a new key.')

  await panel(page).getByRole('button', { name: 'Sign in again' }).click()
  await expect(page).toHaveURL(/\/login/)

  // The old session is gone; a fresh sign-in works, and the key is now the one this administrator made.
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/security')
  await expect(panel(page).getByText('It is strong.')).toBeVisible()
  await expect(panel(page)).toContainText(`by ${E2E_USERS.admin.email}`)
})
