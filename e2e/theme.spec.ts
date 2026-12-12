import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// The light/dark switch (Screener gaps plan, P4) in the running console: the top bar's switch, the
// palette menu's System / Dark / Light, a choice that survives a reload, and the <head> script that puts
// it on <html> before React has loaded (so a light user never sees a dark first paint).

const palette = (page: Page) => page.evaluate(() => document.documentElement.getAttribute('data-palette'))

test('the switch turns the console light and back, and the choice survives a reload', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  const bar = page.locator('header.shell-topbar')
  await expect.poll(() => palette(page)).toBe('nominal') // nothing saved: dark, as always

  await bar.getByRole('button', { name: 'Switch to light mode' }).click()
  await expect.poll(() => palette(page)).toBe('light')
  await expect(bar.getByRole('button', { name: 'Switch to dark mode' })).toBeVisible()

  await page.reload()
  await expect(bar.getByRole('button', { name: 'Switch to dark mode' })).toBeVisible({ timeout: 20_000 })
  expect(await palette(page)).toBe('light')

  await bar.getByRole('button', { name: 'Switch to dark mode' }).click()
  await expect.poll(() => palette(page)).toBe('nominal')
})

test('the saved choice is on <html> before React loads: no dark first paint', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.locator('header.shell-topbar').getByRole('button', { name: 'Switch to light mode' }).click()
  await expect.poll(() => palette(page)).toBe('light')

  // With every script file refused (the stylesheet still loads), only the inline <head> script can set
  // the palette, and the page paints light from its first frame.
  await page.route('**/*', (route) => (route.request().resourceType() === 'script' ? route.abort() : route.continue()))
  await page.goto('/login', { waitUntil: 'load' })
  expect(await palette(page)).toBe('light')
  expect(await page.evaluate(() => document.documentElement.getAttribute('data-theme-mode'))).toBe('light')
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe('light')
  expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe('rgb(245, 245, 245)')
})

test('follow system goes with the operating system, also when it changes', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await login(page, E2E_USERS.pm)
  const bar = page.locator('header.shell-topbar')
  await bar.getByRole('button', { name: 'Switch palette' }).click()
  const modes = page.getByRole('group', { name: 'Mode' })
  await modes.getByRole('button', { name: 'System' }).click()
  await expect.poll(() => palette(page)).toBe('nominal')

  await page.emulateMedia({ colorScheme: 'light' })
  await expect.poll(() => palette(page)).toBe('light')

  await bar.getByRole('button', { name: 'Switch palette' }).click()
  await expect(modes.getByRole('button', { name: 'System' })).toHaveAttribute('aria-pressed', 'true')
  await modes.getByRole('button', { name: 'Dark' }).click()
  await expect.poll(() => palette(page)).toBe('nominal')
})

test('a dark palette picked from the list is remembered for dark mode', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  const bar = page.locator('header.shell-topbar')
  await bar.getByRole('button', { name: 'Switch palette' }).click()
  await page.getByRole('button', { name: 'Caution', exact: true }).click()
  await expect.poll(() => palette(page)).toBe('caution')

  await bar.getByRole('button', { name: 'Switch to light mode' }).click()
  await expect.poll(() => palette(page)).toBe('light')
  await bar.getByRole('button', { name: 'Switch to dark mode' }).click()
  await expect.poll(() => palette(page)).toBe('caution')
})
