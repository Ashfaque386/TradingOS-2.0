import { expect, test } from '@playwright/test'
import { openPage } from './pages'
import { E2E_USERS, login } from './utils'

// Research (Phase 6): the off-day studies of the playbooks. With none run yet the page says when the
// first will run and, for a role that may, offers to run one now; a read-only role is not offered it.

test('Research opens on the playbook studies, and says when the first will run', async ({ page }) => {
  // Stated, not left to the test backend: on a day without a session its own job starts a study half an
  // hour in, so a long run on a weekend or a holiday would find one here.
  await page.route('**/api/v1/research/studies', (route) =>
    route.fulfill({
      json: [],
      headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
    }),
  )
  await login(page, E2E_USERS.pm)
  await openPage(page, '/strategy/research')
  await expect(page.getByRole('heading', { name: 'Research', level: 1 })).toBeVisible()
  await expect(page.getByText('Nothing changes until you approve it.')).toBeVisible()
  await expect(page.getByText(/No study yet\. The first runs on its own tonight after 7 PM/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toBeEnabled()
})

test('a read-only role reads the studies but is not offered to run one', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/strategy/research')
  await expect(page.getByRole('heading', { name: 'Research', level: 1 })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toHaveCount(0)
})
