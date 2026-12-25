import { expect, test } from '@playwright/test'
import { E2E_USERS, api, login, runSeedScript, tokenFor } from './utils'

// The automatic kill switch (Phase 3): the monitor measures equity, trips the switch when the fall
// from its highest point reaches the applied limit, says why on every page, and a human reset
// re-bases the peak so it does not trip again at once. Also Settings > Risk limits: the limit's
// range is checked, a change one person asks for can be turned down by another, with a reason, and an
// administrator on their own can turn off asking a second person and make a change in one step.

type KillSwitch = { tripped: boolean; reset_reason: string | null }
type AuditEntry = { action: string; actor: string; entity_id: string | null }

test('the monitor trips the paper switch on a real drawdown, the banner says why, and a reset re-bases the peak', async ({ page }) => {
  const riskToken = await tokenFor(E2E_USERS.risk)
  const adminToken = await tokenFor(E2E_USERS.admin)
  // Start armed: an earlier spec's switch is put back if it was left tripped.
  const before = await api<KillSwitch>(riskToken, '/api/v1/kill-switch/paper')
  if (before.body.tripped) {
    await api(riskToken, '/api/v1/kill-switch/paper/reset', { method: 'POST', body: { reason: 'e2e: start armed' } })
  }

  runSeedScript('seed_e2e_equity.py', ['--peak', '50000000'])

  await login(page, E2E_USERS.risk)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Equity and drawdown' })).toBeVisible()
  await page.getByRole('region', { name: 'Equity and drawdown' }).getByRole('button', { name: 'Measure now' }).click()

  const banner = page.getByRole('alert').filter({ hasText: 'The paper kill switch is tripped' })
  await expect(banner).toBeVisible({ timeout: 15_000 })
  await expect(banner).toContainText('reached the 15.00% limit')
  await expect(banner).toContainText('peak equity of 50,000,000.00')
  // While the market is open the backend's own minute-by-minute reading can get to the seeded fall
  // before the click does. Then the click finds the switch already tripped, and the panel says so.
  // Either way the switch tripped on the drawdown; the banner above and the audit row below prove it.
  await expect(
    page.getByText(
      /^Measured now(: the limit was reached and the kill switch tripped\.|\. The kill switch was already tripped and stays tripped until it is reset\.)$/,
    ),
  ).toBeVisible()

  // The trip is on the permanent record, attributed to the monitor and not to a person.
  const audit = await api<AuditEntry[]>(adminToken, '/api/v1/audit/entries?limit=100')
  expect(audit.body.some((e) => e.action === 'kill_switch.tripped' && e.actor === 'system:drawdown-monitor' && e.entity_id === 'paper')).toBe(true)

  // Reset it (reason and typed phrase); the same shortfall against the old peak must not trip it again.
  await banner.getByRole('button', { name: /Reset paper kill switch/i }).click()
  const dialog = page.getByRole('dialog', { name: 'Reset the paper kill switch' })
  await dialog.getByLabel('Why is it safe to resume?').fill('E2E: re-based after checking the account')
  await dialog.getByLabel('Type RESET PAPER to confirm').fill('RESET PAPER')
  await dialog.getByRole('button', { name: 'Reset paper kill switch' }).click()
  await expect(banner).toHaveCount(0, { timeout: 15_000 })

  await page.getByRole('region', { name: 'Equity and drawdown' }).getByRole('button', { name: 'Measure now' }).click()
  await expect(page.getByText('Measured now: within the limit.')).toBeVisible({ timeout: 15_000 })
  const after = await api<KillSwitch>(riskToken, '/api/v1/kill-switch/paper')
  expect(after.body.tripped).toBe(false)
})

test('Today shows the equity panel for the paper account', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/')

  const panel = page.getByRole('region', { name: 'Equity and drawdown' })
  await expect(panel).toContainText('The kill switch trips when paper equity falls 15% below')
  // The live account is one press away, and says why it cannot be measured rather than showing nothing.
  await panel.getByRole('group', { name: 'Which equity' }).getByRole('button', { name: 'Live' }).click()
  await expect(panel).toContainText('The kill switch trips when live equity falls 15% below')
  // A portfolio manager may read the history but is not offered the measurement.
  await expect(page.getByRole('button', { name: 'Measure now' })).toHaveCount(0)
})

test('a risk limit is asked for within its range, and someone else can turn it down with a reason', async ({ page }) => {
  await login(page, E2E_USERS.risk)
  await page.goto('/settings/risk-limits')

  await page.getByRole('button', { name: 'Change Max drawdown' }).click()
  const asking = page.getByRole('dialog', { name: 'Change max drawdown' })
  await asking.getByLabel('New limit (%)').fill('0.1')
  await asking.getByRole('button', { name: 'Ask for it' }).click()
  await expect(asking.getByRole('alert')).toHaveText('It must be 0.5% to 100%.')

  const reason = `e2e asked ${Date.now()}`
  await asking.getByLabel('New limit (%)').fill('9')
  await asking.getByLabel('Reason').fill(reason)
  await asking.getByRole('button', { name: 'Ask for it' }).click()
  await expect(asking).toHaveCount(0)
  const change = page.getByTestId('limit-change').filter({ hasText: reason })
  await expect(change).toHaveAttribute('data-status', 'staged')
  await expect(change).toContainText('Max drawdown to 9%')
  await expect(change).toContainText('Asked for by you')
  // Whoever asked cannot agree to it.
  await expect(change.getByRole('button', { name: 'Agree' })).toHaveCount(0)
  await expect(page.getByTestId('limit-max_drawdown_pct')).toContainText('15%')

  // Someone else turns it down, with a reason; nothing is applied.
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/risk-limits')
  await expect(change.getByRole('button', { name: 'Agree' })).toBeVisible()
  await change.getByRole('button', { name: 'Turn down' }).click()
  const dialog = page.getByRole('dialog', { name: 'Turn this change down' })
  await dialog.getByLabel('Reason (optional)').fill('not now')
  await dialog.getByRole('button', { name: 'Turn it down' }).click()

  await expect(change).toHaveAttribute('data-status', 'rejected')
  await expect(change).toContainText('Turned down by you')
  await expect(change).toContainText('not now')
  const catalog = await api<Array<{ name: string; applied: boolean }>>(await tokenFor(E2E_USERS.admin), '/api/v1/risk-limits/catalog')
  expect(catalog.body.find((limit) => limit.name === 'max_drawdown_pct')?.applied).toBe(false)
})

test('an administrator on their own stops asking a second person, and changes a limit in one step', async ({ page }) => {
  const token = await tokenFor(E2E_USERS.admin)
  const SWITCH = '/api/v1/settings/operating-values/second_person'
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/security')
    const asking = page.getByTestId('opv-second_person').getByRole('switch')
    await expect(asking).toBeChecked()

    // It says what goes with it, and cancelling leaves it on.
    await asking.click()
    const warning = page.getByRole('dialog', { name: 'Stop asking a second person' })
    await expect(warning).toContainText('with nobody else checking')
    await warning.getByRole('button', { name: 'Cancel' }).click()
    await expect(asking).toBeChecked()
    await asking.click()
    await warning.getByRole('button', { name: 'Stop asking' }).click()
    await expect(asking).not.toBeChecked()

    await page.goto('/settings/risk-limits')
    await expect(page.getByRole('region', { name: 'What is in force' })).toContainText('You can change one on your own')
    const limit = page.getByTestId('limit-ws_latency_ms') // recorded, not used by anything yet
    await limit.getByRole('button', { name: /^Change / }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('in force as soon as you save it')
    const reason = `e2e alone ${Date.now()}`
    await dialog.getByLabel(/^New limit/).fill('120')
    await dialog.getByLabel('Reason').fill(reason)
    await dialog.getByRole('button', { name: 'Put in force' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(limit).toContainText('120')

    // Asked for, agreed and put in force by the same person, and it says so.
    const change = page.getByTestId('limit-change').filter({ hasText: reason })
    await expect(change).toHaveAttribute('data-status', 'applied')
    for (const step of ['Asked for by you', 'Agreed by you', 'Put in force by you']) await expect(change).toContainText(step)
    await page.screenshot({ path: 'test-results/risk-limits-alone.png', fullPage: true })
  } finally {
    await api(token, SWITCH, { method: 'DELETE' })
  }
})
