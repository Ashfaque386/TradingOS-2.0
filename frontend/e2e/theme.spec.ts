import { expect, test, type Page } from '@playwright/test'
import { THEMES, themeOf, setTheme } from './pages'
import { E2E_USERS, login } from './utils'

// The themes in the running app: the theme button's list, a choice that survives a reload, the <head>
// script that puts it on <html> before React has loaded (so a light user never sees a dark first
// paint), and each theme recolouring the whole page rather than one corner of it.

const pick = async (page: Page, name: string) => {
  await page.getByRole('button', { name: 'Change theme' }).click()
  await page.getByRole('group', { name: 'Theme' }).getByRole('button', { name, exact: true }).click()
}

test('a theme picked from the list is used at once and survives a reload', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await expect.poll(() => themeOf(page)).toBe('midnight') // nothing saved: the default

  await pick(page, 'Espresso')
  await expect.poll(() => themeOf(page)).toBe('espresso')
  await expect(page.getByRole('group', { name: 'Theme' })).toHaveCount(0) // the list closes

  await page.reload()
  await expect(page.getByRole('button', { name: 'Change theme' })).toBeVisible({ timeout: 20_000 })
  expect(await themeOf(page)).toBe('espresso')
  await page.getByRole('button', { name: 'Change theme' }).click()
  await expect(page.getByRole('button', { name: 'Espresso', exact: true })).toHaveAttribute('aria-pressed', 'true')
})

test('the saved theme is on <html> before React loads: no dark first paint', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await pick(page, 'Light')
  await expect.poll(() => themeOf(page)).toBe('light')

  // With every script file refused (the stylesheet still loads), only the inline <head> script can set
  // the theme, and the page paints light from its first frame.
  await page.route('**/*', (route) => (route.request().resourceType() === 'script' ? route.abort() : route.continue()))
  await page.goto('/login', { waitUntil: 'load' })
  expect(await themeOf(page)).toBe('light')
  expect(await page.evaluate(() => document.documentElement.getAttribute('data-theme-mode'))).toBe('light')
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe('light')
  expect(await page.evaluate(() => getComputedStyle(document.body).backgroundColor)).toBe('rgb(244, 246, 251)')
})

test('follow system goes with the operating system, also when it changes, and keeps the dark theme picked', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await login(page, E2E_USERS.pm)
  await pick(page, 'Espresso')
  await pick(page, 'Follow system')
  await expect.poll(() => themeOf(page)).toBe('espresso')

  await page.emulateMedia({ colorScheme: 'light' })
  await expect.poll(() => themeOf(page)).toBe('light')
  await page.emulateMedia({ colorScheme: 'dark' })
  await expect.poll(() => themeOf(page)).toBe('espresso')
})

test('every theme recolours the page, the menu, the panels, the text and the buttons', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  const seen: string[][] = []
  for (const theme of THEMES) {
    await setTheme(page, theme)
    await page.goto('/settings')
    await expect(page.getByRole('heading', { name: 'Trading desk', level: 1 })).toBeVisible({ timeout: 30_000 })
    expect(await themeOf(page)).toBe(theme)
    seen.push(
      await page.evaluate(() => {
        const style = (selector: string) => getComputedStyle(document.querySelector(selector)!)
        return [
          getComputedStyle(document.body).backgroundColor,
          style('.sidebar').backgroundColor,
          style('.sidebar [aria-current]').backgroundColor,
          style('.search-btn').borderTopColor,
          style('h1').color,
          style('.avatar').color,
        ]
      }),
    )
  }
  // Read down each part: four themes, four colours.
  for (let part = 0; part < seen[0].length; part++) expect(new Set(seen.map((colours) => colours[part])).size).toBe(THEMES.length)
})

test('the menu folds to icons, stays folded after a reload, and every icon still says what it is', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  const menu = page.getByRole('navigation', { name: 'Main menu' })
  const wide = (await menu.boundingBox())!.width
  await page.getByRole('button', { name: 'Fold the menu' }).click()
  await expect.poll(async () => (await menu.boundingBox())!.width).toBeLessThan(wide / 2)
  await page.reload()
  await expect(menu).toBeVisible({ timeout: 20_000 })
  expect((await menu.boundingBox())!.width).toBeLessThan(wide / 2)
  await menu.getByRole('link', { name: 'Trades', exact: true }).click()
  await expect(page).toHaveURL('/trades')
})

test('an address from before the pages moved opens the page it became, with what followed it', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  for (const [from, to] of [
    ['/screener/chart?symbol=RELIANCE', '/markets/stock?symbol=RELIANCE'],
    ['/investor-reports', '/trades/reports'],
    ['/mission-control', '/system'],
    ['/analysis?tab=holidays&year=2026', '/system/data?tab=holidays&year=2026'],
    ['/markets/analysis?tab=freshness&symbol=INFY', '/system/data?tab=freshness&symbol=INFY'],
  ]) {
    await page.goto(from)
    await expect(page).toHaveURL(to)
  }

  // Two sections of Settings became pages of Agents.
  await page.goto('/settings?section=gateway')
  await expect(page.getByRole('region', { name: 'Earlier versions' })).toBeVisible()
  await page.goto('/settings?section=skills')
  await expect(page).toHaveURL(/\/agents\/setup/)
})
