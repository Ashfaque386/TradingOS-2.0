import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Research (Phase 6): the off-day studies of the playbooks. The test backend has run none, so the page
// says when the first will run and, for a role that may, offers to run one now; a read-only role is
// not offered it.

test('Research opens on the playbook studies, and says when the first will run', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Research' }).click()
  await expect(page).toHaveURL('/research')
  await expect(page.getByRole('heading', { name: 'Playbook research' })).toBeVisible()
  await expect(page.getByText('Nothing changes until you approve it.')).toBeVisible()
  await expect(page.getByText(/No study yet\. The first runs on its own tonight after 7 PM/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toBeEnabled()
})

test('a read-only role reads the studies but is not offered to run one', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/research')
  await expect(page.getByRole('heading', { name: 'Playbook research' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Run a study now' })).toHaveCount(0)
})
