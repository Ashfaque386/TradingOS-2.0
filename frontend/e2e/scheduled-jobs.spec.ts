import { expect, test, type Page } from '@playwright/test'
import { describeTrigger, jobName } from '../lib/schedule-format'
import { E2E_USERS, api, login, tokenFor } from './utils'

// A scheduled job's time, changed on the Health page, is kept (it used to change the running job
// only, and a restart put the code's schedule back without a word) and can be put back. That a restart
// applies it is proved in the backend tests; here the page: what it says, and the restore.

const SCHEDULER = 'investor_reporting'
const JOB = 'investor_report_weekly_run'

type Job = { scheduler: string; job_id: string; trigger: string; overridden: boolean; default_trigger: string | null }

async function job(token: string): Promise<Job> {
  const { body } = await api<{ jobs: Job[] }>(token, '/api/v1/system/scheduled-jobs')
  return body.jobs.find((j) => j.scheduler === SCHEDULER && j.job_id === JOB)!
}

const NAME = jobName(JOB)

/** Opens the job as a person does, by its name in the list, and gives its window. */
async function openJob(page: Page) {
  await page.goto('/system')
  await page.getByRole('button', { name: NAME, exact: true }).click()
  const dialog = page.getByRole('dialog', { name: NAME })
  await expect(dialog).toBeVisible()
  return dialog
}

test('a changed time says it is kept across restarts and what the app\'s own is, and can be put back', async ({ page }) => {
  const token = await tokenFor(E2E_USERS.admin)
  const original = (await job(token)).trigger
  try {
    await login(page, E2E_USERS.admin)
    const dialog = await openJob(page)

    await dialog.getByLabel('Time, India').fill('09:45')
    await dialog.getByRole('button', { name: 'Change the time' }).click()
    await expect(dialog.getByRole('status').filter({ hasText: 'Saved. It is kept across restarts.' })).toBeVisible()

    await expect(dialog).toContainText('An administrator chose this time, and it is kept across restarts')
    await expect(dialog).toContainText(`The app's own is ${describeTrigger(original)}`) // named
    expect(describeTrigger(original)).toBe('Mondays at 7:00 AM') // and read as a person would
    const mark = page.getByTestId(`customised-${SCHEDULER}-${JOB}`)
    await expect(mark).toHaveText('Time changed')
    const changed = await job(token)
    expect(changed.overridden).toBe(true)
    expect(changed.default_trigger).toBe(original)
    expect(changed.trigger).toContain("hour='9'")
    expect(changed.trigger).toContain("minute='45'")
    expect(changed.trigger).toContain("day_of_week='mon'") // the other fields of the expression are kept

    await dialog.getByRole('button', { name: 'Put back its own time' }).click()
    const confirm = page.getByRole('dialog', { name: `Put “${NAME}” back to its own time?` })
    await expect(confirm).toContainText(describeTrigger(original))
    await confirm.getByRole('button', { name: 'Put it back' }).click()

    await expect(mark).toHaveCount(0)
    const restored = await job(token)
    expect(restored.overridden).toBe(false)
    expect(restored.trigger).toBe(original)
  } finally {
    await api(token, `/api/v1/system/scheduled-jobs/${SCHEDULER}/${JOB}/schedule`, { method: 'DELETE' })
  }
})

test('cancelling that leaves the chosen time in place', async ({ page }) => {
  const token = await tokenFor(E2E_USERS.admin)
  try {
    await api(token, `/api/v1/system/scheduled-jobs/${SCHEDULER}/${JOB}/schedule`, { method: 'PUT', body: { hour: 8, minute: 15 } })
    await login(page, E2E_USERS.admin)
    const dialog = await openJob(page)
    await dialog.getByRole('button', { name: 'Put back its own time' }).click()
    await page.getByRole('dialog', { name: /back to its own time\?$/ }).getByRole('button', { name: 'Cancel' }).click()

    expect((await job(token)).overridden).toBe(true)
    await expect(page.getByTestId(`customised-${SCHEDULER}-${JOB}`)).toBeVisible()
  } finally {
    await api(token, `/api/v1/system/scheduled-jobs/${SCHEDULER}/${JOB}/schedule`, { method: 'DELETE' })
  }
})

test('someone who may not manage jobs sees that a time was chosen and the past runs, but has no way to change or run it', async ({ page }) => {
  const token = await tokenFor(E2E_USERS.admin)
  try {
    await api(token, `/api/v1/system/scheduled-jobs/${SCHEDULER}/${JOB}/schedule`, { method: 'PUT', body: { hour: 8, minute: 15 } })
    await login(page, E2E_USERS.pm)
    const dialog = await openJob(page)

    await expect(page.getByTestId(`customised-${SCHEDULER}-${JOB}`)).toBeVisible()
    await expect(dialog.getByRole('heading', { name: 'Past runs' })).toBeVisible()
    await expect(dialog.getByLabel('Time, India')).toHaveCount(0)
    await expect(dialog.getByRole('button', { name: /^(Change the time|Put back its own time|Run it now)$/ })).toHaveCount(0)
  } finally {
    await api(token, `/api/v1/system/scheduled-jobs/${SCHEDULER}/${JOB}/schedule`, { method: 'DELETE' })
  }
})
