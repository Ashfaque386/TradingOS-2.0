import { expect, test } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { E2E_USERS, api, login, tokenFor } from './utils'

// Settings > Backups: the database backup, made for real (pg_dump, the manifest, the check) through the
// real API, what the page says about it, and deleting old ones with the newest three always kept. The
// backend's folder is emptied first so the "nothing yet" warning is the true starting point; the specs run
// in order and share what they make.

const BACKUPS_DIR = path.resolve(__dirname, '../../backend/backups')

test.describe.configure({ mode: 'serial' })

test.beforeAll(() => {
  fs.rmSync(BACKUPS_DIR, { recursive: true, force: true })
})

test.afterAll(() => {
  fs.rmSync(BACKUPS_DIR, { recursive: true, force: true })
})

/** The database's files in the backup folder. The agents' memory has a folder of its own beside them, when
 *  it holds notes: another spec may have added some. */
const databaseFiles = () => fs.readdirSync(BACKUPS_DIR).filter((name) => name !== 'qdrant').sort()

const section = (page: import('@playwright/test').Page) => page.getByTestId('backups-section')

test('with nothing backed up, the page says there is nothing to restore from', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/backups')

  const summary = section(page).getByTestId('backup-summary-postgres')
  await expect(summary).toHaveText('There is no backup of the database, so nothing to restore it from.')
  await expect(page.getByRole('heading', { name: 'The database has no backup' })).toBeVisible()
  await expect(section(page).getByTestId('backups-postgres').getByTestId('backup-row')).toHaveCount(0)
})

test('Back up now makes a real, checked backup and the page shows it', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/backups')

  await section(page).getByTestId('backup-now').click()

  await expect(section(page).getByTestId('backup-result')).toContainText(/^Backed up and checked: .+ [KM]B\./, { timeout: 120_000 })
  await expect(page.getByRole('heading', { name: /^Backed up today at \d{1,2}:\d{2} [AP]M$/ })).toBeVisible()
  await expect(section(page).getByTestId('backup-summary-postgres')).toHaveCount(0) // nothing to warn of

  const rows = section(page).getByTestId('backups-postgres').getByTestId('backup-row')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toHaveAttribute('data-status', 'ok')
  await expect(rows.first()).toContainText(/\d+ tables, [\d,]+ rows, audit (entry \d+|log empty)/)
  // The only one there is cannot be deleted.
  await expect(rows.first()).toContainText('Protected')
  await expect(rows.first().getByRole('button')).toHaveCount(0)

  // On disk: the dump and its manifest, and nothing half-written left behind.
  const files = databaseFiles()
  expect(files).toHaveLength(2)
  expect(files[0]).toMatch(/^postgres-\d{8}T\d{6}Z\.dump$/)
  expect(files[1]).toMatch(/^postgres-\d{8}T\d{6}Z\.manifest\.json$/)
  const manifest = JSON.parse(fs.readFileSync(path.join(BACKUPS_DIR, files[1]), 'utf-8')) as { sha256: string; tables: Record<string, number> }
  expect(manifest.sha256).toMatch(/^[0-9a-f]{64}$/)
  expect(Object.keys(manifest.tables)).toContain('audit_log')
  // The dump holds the signing keys and password hashes: owner-only.
  expect(fs.statSync(path.join(BACKUPS_DIR, files[0])).mode & 0o077).toBe(0)
})

test('a dump that never finished is listed as unfinished, and the page says the latest attempt failed', async ({ page }) => {
  const later = new Date(Date.now() + 60_000).toISOString().replace(/[-:]/g, '').replace(/\.\d+/, '')
  const unfinished = path.join(BACKUPS_DIR, `postgres-${later}.dump`)
  fs.writeFileSync(unfinished, 'half a dump')
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/backups')

    const rows = section(page).getByTestId('backups-postgres').getByTestId('backup-row')
    await expect(rows).toHaveCount(2)
    await expect(rows.first()).toHaveAttribute('data-status', 'incomplete')
    await expect(rows.first()).toContainText('the dump has no manifest: it did not finish')
    await expect(rows.first()).toContainText('unfinished')
    await expect(rows.nth(1)).toHaveAttribute('data-status', 'ok')
    await expect(section(page).getByTestId('backup-summary-postgres')).toContainText('The latest attempt did not finish and cannot be used.')
  } finally {
    fs.rmSync(unfinished, { force: true })
  }
})

/** Copies the one real backup under earlier dates: usable ones, as older nights would have left them. */
function olderBackups(days: number[]) {
  const [dump, manifest] = databaseFiles()
  const read = JSON.parse(fs.readFileSync(path.join(BACKUPS_DIR, manifest), 'utf-8')) as Record<string, unknown>
  const id = dump.replace(/^postgres-|\.dump$/g, '')
  for (const ago of days) {
    const made = new Date(Date.now() - ago * 86_400_000)
    const older = made.toISOString().replace(/[-:]/g, '').replace(/\.\d+/, '')
    fs.copyFileSync(path.join(BACKUPS_DIR, dump), path.join(BACKUPS_DIR, `postgres-${older}.dump`))
    const text = JSON.stringify(read).replaceAll(id, older)
    const named = { ...(JSON.parse(text) as Record<string, unknown>), created_at: made.toISOString() }
    fs.writeFileSync(path.join(BACKUPS_DIR, `postgres-${older}.manifest.json`), JSON.stringify(named))
  }
}

test('an old backup can be deleted, one or all but the newest, and the newest three cannot', async ({ page }) => {
  olderBackups([1, 2, 3, 4, 5])
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/backups')
  const database = section(page).getByTestId('backups-postgres')
  const rows = database.getByTestId('backup-row')
  await expect(rows).toHaveCount(6)
  await expect(database.locator('[data-protected]')).toHaveCount(3)
  for (const n of [0, 1, 2]) await expect(rows.nth(n)).toHaveAttribute('data-protected', 'true')

  // One: asked first, and cancelling deletes nothing.
  await rows.last().getByRole('button', { name: /^Delete the backup of / }).click()
  const one = page.getByRole('dialog', { name: 'Delete this backup?' })
  await expect(one).toContainText('It cannot be brought back.')
  await one.getByRole('button', { name: 'Cancel' }).click()
  await expect(rows).toHaveCount(6)
  await rows.last().getByRole('button', { name: /^Delete the backup of / }).click()
  await one.getByRole('button', { name: 'Delete it' }).click()
  await expect(section(page).getByTestId('backup-deleted-postgres')).toContainText('Deleted 1 backup')
  await expect(rows).toHaveCount(5)
  expect(databaseFiles()).toHaveLength(10)

  // All but the newest three.
  await database.getByRole('button', { name: 'Delete the rest' }).click()
  await page.getByRole('dialog', { name: 'Delete 2 backups?' }).getByRole('button', { name: 'Delete 2' }).click()
  await expect(rows).toHaveCount(3)
  await expect(database.getByRole('button', { name: 'Delete the rest' })).toHaveCount(0)

  // The server holds the same line, whatever is sent to it.
  const token = await tokenFor(E2E_USERS.admin)
  const { body } = await api<{ postgres: { backups: { backup_id: string }[] } }>(token, '/api/v1/system/backups')
  expect((await api(token, `/api/v1/system/backups/postgres/${body.postgres.backups[0].backup_id}`, { method: 'DELETE' })).status).toBe(409)
  expect((await api(token, '/api/v1/system/backups/postgres/prune', { method: 'POST', body: { keep: 2 } })).status).toBe(422)
  expect(databaseFiles()).toHaveLength(6)
})

test('the market data has its own list, judged on its own', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/backups')

  await expect(section(page).getByTestId('backups-lake')).toBeVisible()
  await expect(section(page).getByTestId('backup-summary-postgres')).toHaveCount(0)
})

test('the page says what no backup holds, and that these are on this computer only', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/backups')

  await page.getByRole('button', { name: 'Show: What no backup holds' }).click()
  const reminder = section(page).getByTestId('key-custody')
  await expect(reminder).toContainText('SECRETS_ENCRYPTION_KEY')
  await expect(reminder).toContainText('cannot be read after a restore')
  await expect(reminder).toContainText('Settings > Security')
  // This test deployment mounts no copy folder, and the page says what that means.
  await expect(section(page).getByTestId('copy-summary')).toContainText('exist only on this computer')
  await expect(section(page).getByTestId('backups-wal')).toHaveCount(0) // no WAL archive configured here
})

test('an administrator sees what the app checks before the first live session', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/system/go-live')

  const card = page.getByRole('region', { name: 'Before the first live session' })
  await expect(card.locator('[data-testid^="readiness-"][data-ok]')).toHaveCount(12)
  // This test deployment has no WAL archive and no live starting capital.
  await expect(card.getByTestId('readiness-wal_archive')).toHaveAttribute('data-ok', 'false')
  // What is missing says where to put it right, and leads there.
  await expect(card.getByTestId('readiness-live_starting_capital').getByRole('link')).toHaveAttribute('href', /^\/settings/)
  await expect(card.getByTestId('readiness-summary')).toContainText('checks pass')
})

test('Settings > Security asks for the encryption key to be kept elsewhere, by fingerprint only', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/security')

  const card = page.getByTestId('encryption-key-card')
  await expect(card.getByText(/fingerprint/).first()).toBeVisible()
  await expect(card).not.toContainText('SECRETS_ENCRYPTION_KEY=')
})

test('anyone else is told who can see the backups, and the API refuses them', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/settings/backups')

  await expect(page.getByText('Only an administrator can see the backups.')).toBeVisible()
  await expect(page.getByTestId('backup-now')).toHaveCount(0)
  await expect(page.getByTestId('backups-postgres')).toHaveCount(0)
  await expect(page.getByTestId('key-custody')).toHaveCount(0)
  await page.goto('/system/go-live')
  await expect(page.getByRole('heading', { name: 'Can the desk trade real money?' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Before the first live session' })).toHaveCount(0)

  for (const user of [E2E_USERS.pm, E2E_USERS.auditor]) {
    const token = await tokenFor(user)
    expect((await api(token, '/api/v1/system/backups')).status).toBe(403)
    expect((await api(token, '/api/v1/system/postgres-backup', { method: 'POST' })).status).toBe(403)
  }
})
