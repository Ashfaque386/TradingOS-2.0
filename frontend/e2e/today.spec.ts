import { expect, test } from '@playwright/test'
import { openPage } from './pages'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Today (Phase 2): the menu's sections, where the day stands, turning the orchestrator on and off and
// what that writes to the decision log, and what a role that may not do so is told.

test.afterEach(async () => {
  // never leave the shared stack's orchestrator on for the next spec
  const admin = await tokenFor(E2E_USERS.admin)
  await api(admin, '/api/v1/orchestrator/control', { method: 'PUT', body: { orchestrator: 'off' } })
})

test('Today is the first page: every section of the menu, the day, what was checked, the money and what is coming', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/')

  const sections = page.getByRole('navigation', { name: 'Main menu' })
  for (const name of ['Today', 'Trades', 'Markets', 'Strategy', 'Agents', 'System', 'Settings']) {
    await expect(sections.getByRole('link', { name, exact: true })).toBeVisible()
  }
  await expect(page.getByRole('region', { name: 'Where the day stands' }).getByRole('heading', { level: 1 })).toHaveText(
    /^(Pre-open|Market open|Winding down|After the close|Market shut)/,
  )
  await expect(page.getByRole('group', { name: 'The day, step by step' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Stocks watched' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'What the agents said' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Coming up' })).toBeVisible()
  await expect(page.getByText('Kill switch', { exact: true })).toBeVisible()
  await expect(page.getByText(/^(On paper|Watching only)$/)).toBeVisible()
})

test('turning the trading day on and off is written to the decision log', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/')
  const run = page.getByRole('switch', { name: 'Run the trading desk' })

  await run.click()
  await expect(run).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByText(`Turned on by ${E2E_USERS.pm.email}.`)).toBeVisible({ timeout: 15_000 })

  await run.click()
  await expect(run).toHaveAttribute('aria-checked', 'false')
  await expect(page.getByText(`Turned off by ${E2E_USERS.pm.email}.`)).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('The trading desk is off: it keeps the clock but watches nothing.')).toBeVisible()
})

test('a risk manager sees the day but may not turn it on, and is told why', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  await page.goto('/')
  await expect(page.getByRole('switch', { name: 'Run the trading desk' })).toBeDisabled()
  await expect(page.getByText('Only an administrator or a portfolio manager may turn the trading desk on or off.')).toBeVisible()
})

test('the replay offers the recorded sessions, or says there are none', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/')
  await page.getByRole('button', { name: 'Replay a day' }).click()
  await expect(
    page.getByLabel('Recorded session').or(page.getByText('No recorded session is kept yet')),
  ).toBeVisible()
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('button', { name: 'Replay a day' })).toBeVisible()
})

test('on a phone the sections are the bottom tab bar and the page does not scroll sideways', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await login(page, E2E_USERS.pm)
  await page.goto('/')
  await openPage(page, '/strategy/research')
  // What the bar has no room for is behind More, and the menu closes behind a page that is picked.
  await page.getByRole('button', { name: 'More' }).click()
  await page.getByRole('navigation', { name: 'Main menu' }).getByRole('link', { name: 'Agents' }).click()
  await expect(page).toHaveURL('/agents')
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(0)
})
