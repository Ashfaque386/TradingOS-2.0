import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// The Trades screen (Phase 5): the playbooks' journal, its totals, the calendar and the reports. The
// test backend has no paper trades from the orchestrator, so each part says so rather than showing
// zeros as if they were results.

test('Trades opens on the playbooks journal, and each part says what it shows', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Trades' }).click()
  await expect(page.getByRole('heading', { name: 'Trades', exact: true })).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Section pages' }).getByRole('link', { name: 'Trades', exact: true })).toBeVisible()

  const totals = page.getByLabel('Totals for the period')
  await expect(totals).toContainText('Net P&L after costs')
  await expect(totals).toContainText('Average R')

  for (const name of ['Day by day', 'Equity curve', 'By playbook', 'By instrument', 'Journal', 'Reports']) {
    await expect(page.getByRole('heading', { name, exact: false }).first()).toBeVisible()
  }
  await expect(page.getByText('No paper trade in this period.')).toBeVisible()
  await expect(page.getByText('The curve draws once two trades have closed.')).toBeVisible()

  // The period switch.
  const periods = page.getByRole('group', { name: 'Period' })
  await periods.getByRole('button', { name: '7 days' }).click()
  await expect(periods.getByRole('button', { name: '7 days' })).toHaveAttribute('aria-pressed', 'true')
})

test('the Paper and Live switch shows one mode at a time, and live lists its orders', async ({ page }) => {
  const modes: string[] = []
  page.on('request', (r) => {
    const url = new URL(r.url())
    if (url.pathname.endsWith('/api/v1/orchestrator/trades') && url.searchParams.get('since')) modes.push(url.searchParams.get('mode') ?? '')
  })
  await login(page, E2E_USERS.admin)
  await page.goto('/trades')
  const switcher = page.getByRole('group', { name: 'Paper or live' })
  await expect(switcher.getByRole('button', { name: 'Paper' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('No paper trade in this period.')).toBeVisible()
  await switcher.getByRole('button', { name: 'Live' }).click()
  await expect(switcher.getByRole('button', { name: 'Live' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('No live trade in this period.')).toBeVisible()
  await expect(page.getByRole('heading', { name: "Today's live orders" })).toBeVisible()
  await expect(page.getByText('No live order is waiting for you.')).toBeVisible()
  expect(modes).toContain('paper')
  expect(modes).toContain('live')
})
