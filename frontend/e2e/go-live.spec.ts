import { expect, test, type Page, type Route } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// System > Go live: whether the desk may trade real money, and the decision a second person makes. The
// test desk has no record to go live on, so the waiting sign-off is stated to the page by a stubbed
// route; what the server allows, and that nobody approves their own request, is proved in the backend tests.

const REQUEST = {
  id: '7d0f4c1e-1111-4222-8333-444455556666',
  subject_type: 'orchestrator',
  subject_id: '7d0f4c1e-9999-4222-8333-444455556666',
  subject_label: 'The trading desk',
  transition_type: 'orchestrator_go_live',
  status: 'pending',
  requested_by: 'a',
  requested_by_label: 'pm@example.com',
  decided_by: null as string | null,
  decided_by_label: null as string | null,
  reason: 'Thirty trades on real prices',
  decision_reason: null as string | null,
  created_at: '2026-12-24T04:00:00Z',
  decided_at: null as string | null,
}

const answer = (route: Route, body: unknown, status = 200) =>
  route.fulfill({
    status,
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
    body: JSON.stringify(body),
  })

/** One request waits; a decision is taken down and shown as made. `refuse` answers with that reason instead. */
async function withRequest(page: Page, refuse?: string) {
  let request = REQUEST
  const sent: unknown[] = []
  await page.routeWebSocket(/\/ws\/sign-off-queue/, () => {}) // the live queue stays silent, so the list is what shows
  await page.route('**/api/v1/approvals*', (route) => (route.request().method() === 'GET' ? answer(route, [request]) : route.fallback()))
  await page.route(`**/api/v1/approvals/${REQUEST.id}/decide`, (route) => {
    if (route.request().method() !== 'POST') return route.fallback()
    const body = route.request().postDataJSON() as { approve: boolean; reason?: string }
    sent.push(body)
    if (refuse) return answer(route, { detail: refuse }, 409)
    request = { ...REQUEST, status: body.approve ? 'approved' : 'rejected', decided_by_label: E2E_USERS.risk.email, decision_reason: body.reason ?? null, decided_at: '2026-12-25T05:00:00Z' }
    return answer(route, request)
  })
  return sent
}

const waiting = (page: Page) => page.getByRole('region', { name: 'Waiting for a decision' })

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test('the page answers whether the desk can trade real money, and shows what is still missing', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  await page.goto('/system/go-live')

  const gate = page.getByRole('region', { name: 'Can the desk trade real money?' })
  await expect(gate).toContainText('Not yet.')
  await expect(gate.locator('li[data-pass]')).toHaveCount(4)
  await expect(gate.getByRole('button', { name: 'Ask for the go-live sign-off' })).toBeDisabled()
  await expect(waiting(page)).toContainText('Nothing is waiting.')
})

test('what only the person can do stands beside the checks, with where to do it', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/system/go-live')

  const list = page.getByRole('region', { name: 'Only you can do these' })
  await expect(list.getByRole('listitem')).toHaveCount(3)
  await expect(list.getByTestId('only-you-static-ip')).toContainText('The app cannot check this.')
  await expect(list.getByTestId('only-you-capital')).toHaveAttribute('data-light', 'amber')
  await expect(list.getByRole('link', { name: 'Set it in Trading desk' })).toHaveAttribute('href', '/settings')
  await expect(list.getByRole('link', { name: 'Sign in under Brokers' })).toHaveAttribute('href', '/settings/brokers')
  await page.screenshot({ path: 'test-results/go-live.png', fullPage: true })
})

test('someone who may not read the checks still sees what has to be done', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  await page.goto('/system/go-live')

  const list = page.getByRole('region', { name: 'Only you can do these' })
  await expect(list.getByRole('listitem')).toHaveCount(3)
  await expect(list.locator('[data-light]')).toHaveCount(0)
})

test('a second person rejects with a reason, and it moves to what was decided before', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  const sent = await withRequest(page)
  await page.goto('/system/go-live')
  await expect(waiting(page)).toContainText('The trading desk: going live')
  await expect(waiting(page)).toContainText('Asked for by pm@example.com, 24 Dec 2026, 9:30 AM. Thirty trades on real prices')

  // Asking first: cancelling decides nothing.
  await waiting(page).getByRole('button', { name: 'Approve' }).click()
  await page.getByRole('dialog', { name: 'Approve: The trading desk: going live' }).getByRole('button', { name: 'Cancel' }).click()
  expect(sent).toEqual([])

  await waiting(page).getByRole('button', { name: 'Reject' }).click()
  const dialog = page.getByRole('dialog', { name: 'Reject: The trading desk: going live' })
  await dialog.getByLabel('Reason (optional)').fill('The win rate is too far from research')
  await dialog.getByRole('button', { name: 'Reject' }).click()

  await expect(dialog).toHaveCount(0)
  expect(sent).toEqual([{ approve: false, reason: 'The win rate is too far from research' }])
  await expect(waiting(page)).toContainText('Nothing is waiting.')
  const row = page.getByRole('region', { name: 'Decided before' }).getByRole('row', { name: /going live/ })
  await expect(row).toContainText('Rejected')
  await expect(row).toContainText('The win rate is too far from research')
  await expect(row).toContainText(E2E_USERS.risk.email)
})

test('a decision the server refuses stays open with its reason', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  await withRequest(page, 'Whoever asked cannot approve it')
  await page.goto('/system/go-live')

  await waiting(page).getByRole('button', { name: 'Approve' }).click()
  const dialog = page.getByRole('dialog', { name: 'Approve: The trading desk: going live' })
  await dialog.getByRole('button', { name: 'Approve' }).click()

  await expect(dialog.getByRole('alert')).toContainText('Whoever asked cannot approve it')
  await expect(waiting(page)).toContainText('The trading desk: going live')
})

test('someone who may not decide sees what waits, and no buttons', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await withRequest(page)
  await page.goto('/system/go-live')

  await expect(waiting(page)).toContainText('The trading desk: going live')
  await expect(waiting(page).getByRole('button')).toHaveCount(0)
})
