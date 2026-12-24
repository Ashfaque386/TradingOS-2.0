import { expect, test } from '@playwright/test'
import { E2E_USERS, login, parseSeedOutput, runSeedScript } from './utils'

// What the trading engine has needed a person for: the panel on Mission Control, the count in the top
// bar that leads to it, and Settings' line about which channels hear them. The episodes
// are written by backend/scripts/seed_e2e_engine_alerts.py, as the broker check, the engine and
// (before December 2026) Alertmanager would leave them; each run has its own symbol, and other specs may leave alerts of
// their own, so nothing here counts alerts in total.

test('Mission Control lists open and cleared alerts', async ({ page }) => {
  const { symbol, suffix } = parseSeedOutput(runSeedScript('seed_e2e_engine_alerts.py'))

  await login(page, E2E_USERS.pm)
  await page.goto('/mission-control')
  const panel = page.getByRole('region', { name: 'Engine alerts' })
  await expect(panel).toBeVisible()

  const stalled = panel.getByTestId('engine-alert').filter({ hasText: `The orchestrator's loop has stopped (${suffix})` })
  await expect(stalled).toHaveAttribute('data-state', 'open')
  await expect(stalled).toContainText('No tick for 3 minutes while the market is open.')
  await expect(stalled).toContainText('Raised by: Prometheus')
  await expect(stalled).toContainText(/Open for 1[23] min/)
  await expect(stalled).toContainText('Sent to the channels')

  const prometheus = panel.getByTestId('engine-alert').filter({ hasText: `arriving too old to act on (${suffix})` })
  await expect(prometheus).toContainText('Raised by: Prometheus')

  // What has cleared stays in the panel, folded away.
  const cleared = panel.locator('details.pt-engine-cleared')
  await cleared.locator('summary').click()
  const stop = cleared.getByTestId('engine-alert').filter({ hasText: `${symbol}: stop hit, trade closed` })
  await expect(stop).toContainText('Raised by: Engine')
  await expect(stop).toContainText('Happened at the time shown')
  const refused = cleared.getByTestId('engine-alert').filter({ hasText: `e2e${suffix.toLowerCase()} rejected the stored credentials` })
  await expect(refused).toContainText('Raised by: Broker check')
  await expect(refused).toContainText('Cleared before it was sent')

})

test('the top bar counts open alerts from any page and leads to the panel', async ({ page }) => {
  runSeedScript('seed_e2e_engine_alerts.py')

  await login(page, E2E_USERS.risk)
  const chip = page.getByTestId('engine-alerts-chip')
  await expect(chip).toBeVisible({ timeout: 15_000 })
  await expect(chip).toHaveAttribute('aria-label', /open engine alerts?, \d+ critical/)
  await expect(chip).toHaveAttribute('href', '/mission-control#engine-alerts')

  await chip.click()

  await expect(page).toHaveURL(/\/mission-control#engine-alerts$/)
  await expect(page.getByRole('region', { name: 'Engine alerts' })).toBeVisible()
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })

  test('the top bar fits a 390 px phone with every control on screen and named', async ({ page }) => {
    runSeedScript('seed_e2e_engine_alerts.py') // the alerts chip too: the widest the bar gets

    await login(page, E2E_USERS.risk)
    await expect(page.getByTestId('engine-alerts-chip')).toBeVisible({ timeout: 15_000 })
    const bar = page.locator('header.shell-topbar')
    const clipped = await bar.evaluate((header) => header.scrollWidth - header.clientWidth)
    expect(clipped).toBeLessThanOrEqual(0)

    const controls = [
      bar.getByRole('button', { name: 'Open command palette' }),
      page.getByTestId('engine-alerts-chip'),
      bar.getByRole('button', { name: 'Switch to light mode' }),
      bar.getByRole('button', { name: 'Switch palette' }),
      bar.getByRole('button', { name: 'Power save mode' }),
      bar.getByRole('button', { name: E2E_USERS.risk.email, exact: true }),
    ]
    for (const control of controls) {
      await expect(control).toBeVisible()
      const box = await control.boundingBox()
      expect(box).not.toBeNull()
      expect(box!.x).toBeGreaterThanOrEqual(0)
      expect(box!.x + box!.width).toBeLessThanOrEqual(390)
      expect(box!.width).toBeGreaterThanOrEqual(24) // WCAG 2.2 AA target size
    }

    await bar.getByRole('button', { name: E2E_USERS.risk.email, exact: true }).click()
    await expect(page.getByRole('button', { name: 'Logout' })).toBeVisible()
  })
})

test('an auditor can read the alerts too, and nothing on the panel changes them', async ({ page }) => {
  const { suffix } = parseSeedOutput(runSeedScript('seed_e2e_engine_alerts.py'))

  await login(page, E2E_USERS.auditor)
  await page.goto('/mission-control')

  const panel = page.getByRole('region', { name: 'Engine alerts' })
  await expect(panel.getByTestId('engine-alert').filter({ hasText: `The orchestrator's loop has stopped (${suffix})` })).toBeVisible()
  // Reading only: an alert closes when its problem is gone, there is no dismiss.
  await expect(panel.getByRole('button', { name: /dismiss|acknowledge|silence/i })).toHaveCount(0)
})

test('Settings says which channels hear engine alerts', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings?section=notifications')

  const line = page.getByTestId('engine-alert-channels')
  await expect(line).toBeVisible()
  // This test deployment has no notification channel set up.
  await expect(line).toHaveAttribute('data-tone', 'warn')
  await expect(line).toContainText('No channel takes engine alerts')
  await expect(page.getByRole('button', { name: 'Send a test alert' })).toBeDisabled()
})
