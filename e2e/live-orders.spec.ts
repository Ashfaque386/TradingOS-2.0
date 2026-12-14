import { expect, type Page, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Live mode's orders on Today (Phase 7). The answers for the orders are stubbed: nothing here may
// reach a broker. The button sends only when the order's own words are typed, and the approval is
// posted with exactly those words; a role that may not decide is told who does.

const PHRASE = 'BUY 44 SBIN K7Q2'

function ticket(over: Record<string, unknown> = {}) {
  return {
    id: 't-1', day: '2026-12-15', kind: 'entry', trade_id: null, symbol: 'SBIN', side: 'buy', quantity: 44,
    product: 'MIS', phrase: PHRASE, status: 'waiting', autonomous: false,
    words: 'Buy 44 SBIN at market, live (opening-range breakout): planned entry ₹1,120.00, stop ₹1,115.50, target ₹1,129.00 on SBIN, out by 3:10 PM. The most it can lose: ₹220 with costs.',
    plan: {}, created_at: new Date().toISOString(), expires_at: new Date(Date.now() + 110_000).toISOString(),
    decided_by: null, decided_at: null, broker_name: null, broker_order_id: null, quote_price: null,
    fill_price: null, reason: null, ...over,
  }
}

async function stub(page: Page, posted: unknown[]) {
  await page.route('**/api/v1/orchestrator/live-orders**', async (route) => {
    const req = route.request()
    if (req.method() === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([ticket(), ticket({ id: 't-0', symbol: 'TCS', side: 'sell', quantity: 10, status: 'filled', fill_price: 2554.4, created_at: '2026-12-15T04:00:00Z' })]) })
    }
    posted.push({ url: req.url(), body: req.postDataJSON() })
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(ticket({ status: 'submitted', broker_name: 'zerodha', decided_by: 'e2e.risk@example.com' })) })
  })
}

test('a live entry is sent only on its own words', async ({ page }) => {
  const posted: unknown[] = []
  await stub(page, posted)
  await login(page, E2E_USERS.risk)
  await page.goto('/')
  const panel = page.getByRole('region', { name: 'Live orders' })
  await expect(panel.getByText(/Buy 44 SBIN at market, live/)).toBeVisible()
  await expect(panel.getByText(/Expires in \d:\d\d/)).toBeVisible()
  await expect(panel.getByText('Filled at ₹2,554.40')).toBeVisible()
  const send = panel.getByRole('button', { name: 'Send to the broker' })
  await expect(send).toBeDisabled()
  const box = panel.getByLabel(`To send it, type ${PHRASE}`)
  await box.fill('yes')
  await expect(send).toBeDisabled()
  await box.fill('buy 44 sbin k7q2')
  await expect(send).toBeEnabled()
  await send.click()
  await expect(panel.getByText('At the broker (zerodha)')).toBeVisible()
  expect(posted).toEqual([{ url: expect.stringContaining('/live-orders/t-1/approve'), body: { words: 'buy 44 sbin k7q2' } }])
})

test('a portfolio manager sees the order but is told who decides', async ({ page }) => {
  await stub(page, [])
  await login(page, E2E_USERS.pm)
  await page.goto('/')
  const panel = page.getByRole('region', { name: 'Live orders' })
  await expect(panel.getByText(/Buy 44 SBIN at market, live/)).toBeVisible()
  await expect(panel.getByText('An administrator or a risk manager approves or declines it.')).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Send to the broker' })).toHaveCount(0)
})
