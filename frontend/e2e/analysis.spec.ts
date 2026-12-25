import { expect, test, type Route } from '@playwright/test'
import { E2E_USERS, api, login, tokenFor } from './utils'

// System > Data's tabs, and the connections on System > Health saying what the broker said, not what the clock says.

function respond(route: Route, body: unknown, status = 200) {
  const origin = route.request().headers()['origin'] ?? '*'
  return route.fulfill({
    status,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': origin, 'access-control-allow-credentials': 'true' },
    body: JSON.stringify(body),
  })
}

test('the view tabs are a tab list: arrow keys move between them and open them', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/system/data')
  const tabs = page.getByRole('tablist', { name: 'Data views' })
  await expect(tabs).toBeVisible()

  const first = tabs.getByRole('tab', { name: 'Downloads' })
  await expect(first).toHaveAttribute('aria-selected', 'true')
  await first.focus()
  await page.keyboard.press('End')

  await expect(tabs.getByRole('tab', { name: 'Broker check' })).toHaveAttribute('aria-selected', 'true')
  await expect(first).toHaveAttribute('aria-selected', 'false')
})

test('the connections list the brokers and the AI models', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/system')

  await expect(page.getByRole('region', { name: 'AI models' }).getByRole('listitem').first()).toBeVisible()
  await expect(page.getByRole('region', { name: 'Brokers' })).toContainText('Orders can be sent')
})

test('a broker that refused its token is shown as refused, not as valid by the clock', async ({ page }) => {
  const token = await tokenFor(E2E_USERS.admin)
  const real = await api<Array<Record<string, unknown>>>(token, '/api/v1/broker-credentials')
  const refused = real.body.map((broker, index) =>
    index === 0
      ? { ...broker, configured: true, token_status: 'valid', feed_rejected_at: '2026-10-30T09:20:00Z', feed_rejection_status: 401 }
      : broker,
  )
  const name = String(refused[0].broker)

  await login(page, E2E_USERS.pm)
  await page.route('**/api/v1/broker-credentials', (route) => respond(route, refused))
  await page.goto('/system')

  const broker = page.getByRole('region', { name: 'Brokers' }).getByRole('listitem').filter({ hasText: new RegExp(name, 'i') })
  await expect(broker).toContainText('Refused the stored sign-in (HTTP 401), so live prices are not flowing.')
  await expect(broker).not.toContainText('Signed in')
})

test('connections that cannot be read say so, with a way to try again', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.route('**/api/v1/broker-credentials', (route) => respond(route, { detail: 'down' }, 500))
  await page.goto('/system')

  const notice = page.getByRole('alert').filter({ hasText: 'Could not load what the app is connected to' })
  await expect(notice).toBeVisible()
  await expect(notice.getByRole('button', { name: 'Try again' })).toBeVisible()
})
