import { expect, test, type Page, type Route } from '@playwright/test'
import { PAGE_IDS, SETTINGS_PAGES, settingsHref } from '../lib/settings-view'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Settings: a page for each thing, reached from its menu, from the find box or by an address, old ones
// included; and removing a saved key asks first. The keys and brokers themselves are stated to the page
// by stubbed routes, so no real credential is touched.

function respond(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    headers: {
      'access-control-allow-origin': route.request().headers()['origin'] ?? '*',
      // every console request carries credentials, and a browser refuses a faked answer without this
      'access-control-allow-credentials': 'true',
    },
    body: status === 204 ? '' : JSON.stringify(body),
  })
}

const menu = (page: Page) => page.getByRole('navigation', { name: 'Settings pages' })
const link = (page: Page, name: string) => menu(page).getByRole('link', { name, exact: true })

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test.describe('getting to a page', () => {
  test('Settings opens on the trading desk; the menu opens the others, and a reload stays there', async ({ page }) => {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings')
    await expect(page.getByRole('heading', { name: 'Trading desk', level: 1 })).toBeVisible()
    await expect(link(page, 'Trading desk')).toHaveAttribute('aria-current', 'page')
    await expect(menu(page).getByRole('link')).toHaveCount(PAGE_IDS.length)

    await link(page, 'Security').click()
    await expect(page).toHaveURL('/settings/security')
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Security', level: 1 })).toBeVisible()
    await expect(link(page, 'Security')).toHaveAttribute('aria-current', 'page')
  })

  test('an address from before the pages were split opens the page it became', async ({ page }) => {
    await login(page, E2E_USERS.admin)
    for (const [section, id] of [
      ['operating', 'trading-desk'],
      ['risk', 'risk-limits'],
      ['holidays', 'nse-calendar'],
      ['macro', 'economic-calendar'],
      ['universe', 'fo-stocks'],
      ['broker', 'brokers'],
      ['llm', 'ai-models'],
      ['notifications', 'alerts'],
      ['users', 'users'],
      ['security', 'security'],
      ['backups', 'backups'],
    ] as const) {
      await page.goto(`/settings?section=${section}`)
      await expect(page.getByRole('heading', { name: SETTINGS_PAGES[id].label, level: 1 })).toBeVisible()
      expect(new URL(page.url()).pathname).toBe(settingsHref(id))
    }
  })

  test('the find box turns up a setting whichever page it is on, ready to change, and the page it is on', async ({ page }) => {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/users')
    await page.getByRole('searchbox', { name: 'Find a setting' }).fill('days to an option')
    const row = page.getByTestId('opv-paper_options_min_days_to_expiry')
    await expect(row).toContainText('Trading desk, What it trades')
    await expect(row.getByRole('textbox')).toBeEditable()

    await page.getByRole('searchbox', { name: 'Find a setting' }).fill('holidays')
    await page.getByRole('link', { name: 'Open NSE calendar' }).click()
    await expect(page).toHaveURL('/settings/nse-calendar')
    await expect(page.getByRole('heading', { name: 'NSE calendar', level: 1 })).toBeVisible()

    await page.getByRole('searchbox', { name: 'Find a setting' }).fill('zzz')
    await expect(page.getByRole('status').filter({ hasText: 'Nothing matches.' })).toBeVisible()
  })

  test.describe('on a phone', () => {
    test.use({ viewport: { width: 390, height: 844 } })

    test('the menu is a list to pick from', async ({ page }) => {
      await login(page, E2E_USERS.admin)
      await page.goto('/settings')
      await expect(menu(page)).toBeHidden()
      await page.getByRole('combobox', { name: 'Settings page' }).selectOption({ label: 'Backups' })
      await expect(page).toHaveURL('/settings/backups')
      await expect(page.getByRole('heading', { name: 'Backups', level: 1 })).toBeVisible()
    })
  })
})

test('Appearance shows each theme and puts the app in the one picked', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings/appearance')
  const theme = () => page.evaluate(() => document.documentElement.getAttribute('data-theme'))
  for (const [name, id] of [['Espresso', 'espresso'], ['Light', 'light'], ['High contrast', 'contrast'], ['Midnight', 'midnight']]) {
    const card = page.getByRole('group', { name: 'Theme' }).getByRole('button', { name, exact: true })
    await card.click()
    await expect(card).toHaveAttribute('aria-pressed', 'true')
    await expect.poll(theme).toBe(id)
  }
})

test.describe('removing a saved key asks first', () => {
  test('a broker’s: the dialog names the broker, cancelling deletes nothing, confirming deletes it', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const real = await api<Array<Record<string, unknown>>>(token, '/api/v1/broker-credentials')
    const configured = real.body.map((broker) => (broker.broker === 'upstox' ? { ...broker, configured: true, token_status: 'valid' } : broker))
    let deletes = 0

    await login(page, E2E_USERS.admin)
    await page.route('**/api/v1/broker-credentials', (route) => (route.request().method() === 'GET' ? respond(route, configured) : route.fallback()))
    await page.route('**/api/v1/broker-credentials/upstox', (route) => {
      if (route.request().method() !== 'DELETE') return route.fallback()
      deletes += 1
      return respond(route, null, 204)
    })
    await page.goto('/settings/brokers')
    const broker = page.getByTestId('broker-upstox')
    // A saved key is out of the way until it is asked for.
    await expect(broker.getByLabel('API key')).toBeHidden()
    await broker.getByText('Key, secret and return address').click()

    await broker.getByRole('button', { name: 'Remove', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Remove Upstox’s key?' })
    await expect(dialog).toContainText('cannot be read back')
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toHaveCount(0)
    expect(deletes).toBe(0)

    await broker.getByRole('button', { name: 'Remove', exact: true }).click()
    await dialog.getByRole('button', { name: 'Remove', exact: true }).click()
    await expect.poll(() => deletes).toBe(1)
  })

  test('an AI provider’s: the dialog says it leaves the order, and cancelling changes nothing', async ({ page }) => {
    let writes = 0
    await login(page, E2E_USERS.admin)
    await page.route('**/api/v1/settings/llm-providers', (route) =>
      route.request().method() === 'GET'
        ? respond(route, [{ provider: 'anthropic', configured: true, base_url: null, in_fallback_order: true, default_model: null, builtin_default_model: null }])
        : route.fallback(),
    )
    await page.route(/\/api\/v1\/(settings\/llm-providers\/anthropic|gateway\/llm-provider-order)$/, (route) => {
      if (route.request().method() !== 'GET') writes += 1
      return route.fallback()
    })
    await page.goto('/settings/ai-models')
    const provider = page.getByTestId('provider-anthropic')
    await provider.locator('summary').click()

    await provider.getByRole('button', { name: 'Remove', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: 'Remove Anthropic’s key?' })
    await expect(dialog).toContainText('leaves the order')
    await dialog.getByRole('button', { name: 'Cancel' }).click()

    await expect(dialog).toHaveCount(0)
    expect(writes).toBe(0)
  })
})
