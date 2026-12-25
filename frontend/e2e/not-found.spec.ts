import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// An address the app does not have: the frame stays, and the page says so and offers two ways on.

test('an unknown address says there is no such page, inside the app, with a way to search', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  for (const address of ['/nowhere', '/system/nowhere']) {
    await page.goto(address)
    await expect(page.getByRole('heading', { name: 'There is no such page', level: 1 })).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'Main menu' })).toBeVisible()
  }

  await page.getByRole('main').getByRole('button', { name: 'Search' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.keyboard.press('Escape')

  await page.getByRole('main').getByRole('link', { name: 'Go to Today' }).click()
  await expect(page).toHaveURL('/')
})
