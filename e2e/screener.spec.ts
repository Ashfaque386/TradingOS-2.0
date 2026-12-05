import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// The Screener section against a real backend and frontend: reachable from the navigation for every
// role, on a desktop and on a phone, each view with its not-advice notice and an honest
// "not available yet" state (nothing ranked, no prices) until the minute screener exists.

const VIEWS = [
  { link: 'Liquidity Board', path: '/screener' },
  { link: 'Order Block Chart', path: '/screener/chart' },
  { link: 'Market Overview', path: '/screener/overview' },
  { link: 'Method', path: '/screener/method' },
]

for (const [name, user] of Object.entries(E2E_USERS)) {
  test(`the ${name} role opens the Screener from the sidebar`, async ({ page }) => {
    await login(page, user)
    await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Screener' }).first().click()
    await expect(page).toHaveURL('/screener')
    await expect(page.getByRole('heading', { level: 1, name: 'Liquidity Board' })).toBeVisible()
  })
}

test('each view says it is analytics, not advice, and shows no made-up data', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')
  const views = page.getByRole('navigation', { name: 'Screener views' })

  for (const view of VIEWS) {
    await views.getByRole('link', { name: view.link, exact: true }).click()
    await expect(page).toHaveURL(view.path)
    await expect(page.getByRole('heading', { level: 1, name: view.link })).toBeVisible()
    await expect(views.getByRole('link', { name: view.link, exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(page.getByRole('complementary', { name: 'Not investment advice' })).toContainText(
      'Analytics, not investment advice',
    )
    await expect(page.getByRole('region', { name: 'Not available yet' })).toBeVisible()
    await expect(page.getByRole('table')).toHaveCount(0)
  }
})

test('the board says the existing daily screener keeps running until it is upgraded', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/screener')
  await expect(page.getByRole('region', { name: 'Not available yet' })).toContainText('07:30 IST')
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test('the Screener is in the menu and its views fit the screen', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await page.getByRole('button', { name: 'More sections' }).click()
    await page.getByRole('navigation', { name: 'All sections' }).getByRole('link', { name: 'Screener' }).click()
    await expect(page).toHaveURL('/screener')
    await expect(page.getByRole('heading', { level: 1, name: 'Liquidity Board' })).toBeVisible()

    // The page does not scroll sideways; the views' own strip may, inside itself.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow).toBeLessThanOrEqual(0)

    const views = page.getByRole('navigation', { name: 'Screener views' })
    await views.getByRole('link', { name: 'Method', exact: true }).click()
    await expect(page).toHaveURL('/screener/method')
    // Touch targets of at least 44 px (WCAG 2.5.5 guidance the console follows on mobile).
    const box = await views.getByRole('link', { name: 'Method', exact: true }).boundingBox()
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44)
  })
})
