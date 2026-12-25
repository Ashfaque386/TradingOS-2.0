import { readFileSync } from 'node:fs'
import { type Locator, type Page, expect, test } from '@playwright/test'
import { openPage } from './pages'
import { API_BASE_URL, E2E_USERS, api, login, tokenFor } from './utils'

// The Audit Log is for the auditor and the administrator only, reads the hash-chained record, and
// lets the administrator re-verify the chain. (Any sign-in is itself an audited action, so there is
// always at least one entry by the time a spec opens the page, and signing in again is how a spec
// makes more.)

const ANY_COUNT = /^[1-9][\d,]* (entry|entries)( found)?$/
const FOUND_COUNT = /^[\d,]+ (entry|entries) found$/
const ADMIN = E2E_USERS.admin.email

const count = (page: Page) => page.getByTestId('audit-count')
const rows = (page: Page) => page.locator('tr[data-entry]')
const who = (page: Page) => page.locator('label', { hasText: /^Who/ }).getByRole('combobox')
/** The numbers the entries carry, in the order they are listed. */
const numbers = (list: Locator) => list.evaluateAll((all) => all.map((one) => Number(one.getAttribute('data-entry'))))

/** How many entries the server says match, read from the header the page itself relies on. */
async function serverTotal(token: string, query = ''): Promise<number> {
  const res = await fetch(`${API_BASE_URL}/api/v1/audit/entries?limit=1${query}`, { headers: { Authorization: `Bearer ${token}` } })
  return Number(res.headers.get('x-total-count'))
}

/** Makes one entry the administrator is the actor of, about a thing with an id of its own: a new account. */
async function seedEntity(): Promise<string> {
  const created = await api<{ id: string }>(await tokenFor(E2E_USERS.admin), '/api/v1/admin/users', {
    method: 'POST',
    body: { email: `e2e.audit.${Date.now()}@example.com`, password: 'E2eAuditSeed!2026', role: 'ReadOnlyAuditor' },
  })
  expect(created.status).toBe(201)
  return created.body.id
}

test('the read-only auditor reads the log, opens an entry and filters it', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')

  await expect(page.getByRole('heading', { name: 'Audit log' })).toBeVisible()
  await expect(count(page)).toHaveText(ANY_COUNT)

  const firstToggle = page.getByRole('button', { name: /^Open entry/ }).first()
  await firstToggle.click()
  await expect(page.getByRole('button', { name: /^Close entry/ }).first()).toHaveAttribute('aria-expanded', 'true')
  // The two hashes that chain the entry to the one before it are shown whole, 64 characters each.
  await expect(page.getByText('Hash of the entry before')).toBeVisible()
  await expect(page.getByText('Hash of this entry')).toBeVisible()
  await expect(page.getByTestId('audit-hash')).toHaveText([/^[0-9a-f]{64}$/, /^[0-9a-f]{64}$/])

  await page.getByLabel('Search the log').fill('no-such-entry-anywhere')
  await expect(page.getByText('No entry matches these filters.')).toBeVisible()
  await expect(count(page)).toHaveText('0 entries found')

  await page.getByRole('button', { name: 'Clear the filters' }).click()
  await expect(page.getByText('No entry matches these filters.')).toHaveCount(0)
  await expect(page.getByLabel('Search the log')).toHaveValue('')
})

test('the log is paged on the server: every page, in order, to the very last entry', async ({ page }) => {
  for (let i = 0; i < 60; i += 1) await tokenFor(E2E_USERS.auditor) // each sign-in is one more entry
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)

  await expect(page.getByText(/^Showing 1–25 of [\d,]+ entries$/)).toBeVisible()
  await expect(rows(page)).toHaveCount(25)
  const [firstOnPageOne] = await numbers(rows(page))

  // Wait for the second page's own request, so a slow runner shows as "the request never came back"
  // rather than as a missing line of text.
  const secondPage = page.waitForResponse((r) => r.url().includes('/audit/entries') && r.url().includes('offset=25'), { timeout: 30_000 })
  await page.getByRole('button', { name: 'Next page' }).click()
  expect((await secondPage).status()).toBe(200)
  await expect(page.getByText(/^Showing 26–50 of [\d,]+ entries$/)).toBeVisible()
  const [firstOnPageTwo] = await numbers(rows(page))
  // Newest first, so the second page starts with an older entry than the first page did.
  expect(firstOnPageTwo).toBeLessThan(firstOnPageOne)

  await page.getByRole('button', { name: 'Last page' }).click()
  await expect(page.getByRole('button', { name: 'Next page' })).toBeDisabled()
  await expect(page.getByText(/^This page stays as it is/)).toBeVisible()
  await page.getByRole('button', { name: 'First page' }).click()
  await expect(page.getByText('New entries appear here by themselves.')).toBeVisible()

  await page.getByText('More filters').click()
  await page.getByLabel('Rows on a page').selectOption('100')
  await expect(page.getByText(/^Showing 1–\d+ of [\d,]+ entries$/)).toBeVisible()
  await expect.poll(() => rows(page).count()).toBeGreaterThan(25)
})

test('Next, clicked as the page opens, is not undone when the search box settles', async ({ page }) => {
  for (let i = 0; i < 30; i += 1) await tokenFor(E2E_USERS.auditor) // more than one page of entries
  await login(page, E2E_USERS.auditor)
  // The search box applies 300 ms after the page opens even when nothing was typed. Holding the page's
  // timers makes "the click came first" the order every time, which on a fast machine is chance.
  const now = new Date()
  await page.clock.install({ time: now })
  await page.clock.pauseAt(new Date(now.getTime() + 1_000))
  await page.goto('/system/audit')
  await expect(page.getByText(/^Showing 1–25 of [\d,]+ entries$/)).toBeVisible()

  await page.getByRole('button', { name: 'Next page' }).click()
  await expect(page.getByText(/^Showing 26–50 of [\d,]+ entries$/)).toBeVisible()

  await page.clock.runFor(1_000)
  await expect(page.getByText(/^Showing 26–50 of [\d,]+ entries$/)).toBeVisible()
})

test('a filter is applied by the server: only that actor’s entries, counted, and kept in the address', async ({ page }) => {
  await seedEntity()
  const token = await tokenFor(E2E_USERS.auditor)
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)

  await who(page).selectOption(ADMIN)

  await expect(count(page)).toHaveText(FOUND_COUNT)
  const names = page.getByTitle('What they have done').filter({ visible: true })
  expect(await names.count()).toBeGreaterThan(0)
  for (const name of await names.allInnerTexts()) expect(name.trim()).toBe(ADMIN)
  await expect.poll(() => page.url()).toContain(`actor=${encodeURIComponent(ADMIN)}`)
  const expected = await serverTotal(token, `&actor=${encodeURIComponent(ADMIN)}`)
  expect(expected).toBeGreaterThan(0)
  await expect(count(page)).toHaveText(`${expected.toLocaleString('en-IN')} ${expected === 1 ? 'entry' : 'entries'} found`)

  await page.getByRole('button', { name: 'Clear the filters' }).click()
  await expect(count(page)).toHaveText(ANY_COUNT)
  await expect.poll(() => page.url()).not.toContain('actor=')
})

test('a link can open the log already narrowed to one thing', async ({ page }) => {
  const entityId = await seedEntity()

  await login(page, E2E_USERS.auditor)
  await page.goto(`/system/audit?entity_id=${encodeURIComponent(entityId)}`)

  await expect(page.getByLabel('Exact id')).toHaveValue(entityId)
  await expect(count(page)).toHaveText('1 entry found')
  await expect(rows(page).getByRole('button', { name: `Everything recorded for ${entityId}` })).toHaveCount(1)
})

test('an entity opens its whole trace, oldest first, and the log can be narrowed to it', async ({ page }) => {
  const entityId = await seedEntity()
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)
  await page.getByLabel('Search the log').fill(entityId)
  await expect(count(page)).toHaveText('1 entry found')

  const traceButton = page.getByRole('button', { name: `Everything recorded for ${entityId}` })
  await traceButton.click()

  const dialog = page.getByRole('dialog', { name: `Everything recorded for ${entityId}` })
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('li[data-entry]').first()).toBeVisible() // the trace fills when its request answers
  const sequences = await numbers(dialog.locator('li[data-entry]'))
  expect(sequences.length).toBeGreaterThan(0)
  expect(sequences).toEqual([...sequences].sort((a, b) => a - b)) // oldest first

  await dialog.getByText('What was recorded').first().click()
  await expect(dialog.getByTestId('audit-hash').first()).toHaveText(/^[0-9a-f]{64}$/)

  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)

  await traceButton.click()
  await page.getByRole('button', { name: 'Show only these in the log' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByLabel('Exact id')).toHaveValue(entityId)
})

test('an actor opens a summary of what they have done, and the log can be narrowed to them', async ({ page }) => {
  const entityId = await seedEntity()
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)
  await page.getByLabel('Search the log').fill(entityId)
  await expect(count(page)).toHaveText('1 entry found')

  const actor = ADMIN
  await rows(page).getByRole('button', { name: actor }).click()

  const dialog = page.getByRole('dialog', { name: actor })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('First', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Latest', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('table', { name: 'What they did, most often first' })).toBeVisible()
  const counts = await dialog.locator('td[data-count]').evaluateAll((all) => all.map((one) => Number(one.getAttribute('data-count'))))
  expect(counts.length).toBeGreaterThan(0)
  expect(counts).toEqual([...counts].sort((a, b) => b - a)) // most frequent first

  await dialog.getByRole('button', { name: 'Show only theirs in the log' }).click()
  await expect(who(page)).toHaveValue(actor)
})

test('an export follows the filters: only what the page is showing is in the file', async ({ page }) => {
  await seedEntity()
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)
  const actor = ADMIN
  await who(page).selectOption(actor)
  await expect(count(page)).toHaveText(FOUND_COUNT)

  await page.getByRole('button', { name: 'Save a copy' }).click()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: /NDJSON/ }).click()])

  const lines = readFileSync((await download.path()) as string, 'utf-8').trim().split('\n')
  expect(lines.length).toBeGreaterThan(0)
  for (const line of lines) expect((JSON.parse(line) as { actor: string }).actor).toBe(actor)
})

test('a range that ends before it starts is named, not shown as an empty log', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)

  await page.getByText('More filters').click()
  await page.getByLabel('From, India time').fill('2026-11-02T10:00')
  await page.getByLabel('To, India time').fill('2026-11-02T09:00')

  await expect(page.getByRole('alert').filter({ hasText: 'The end of the range is before its start.' })).toBeVisible()
})

test('the auditor cannot run the chain verification, the administrator can and sees what was checked', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(page.getByText('Not checked since you opened this page')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Check it now' })).toHaveCount(0)

  await login(page, E2E_USERS.admin)
  await page.goto('/system/audit')
  await page.getByRole('button', { name: 'Check it now' }).click()
  await expect(page.getByText('Not checked since you opened this page')).toHaveCount(0)

  const result = page.getByRole('list', { name: 'What was checked' })
  await expect(result.getByRole('listitem')).toHaveCount(3)
  await expect(result.getByText('Hash chain in the database: holds')).toBeVisible()
  await expect(result.getByText(/entries checked; every link matches the entry before it/)).toBeVisible()
})

test('the auditor can export the log as a file', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/system/audit')
  await expect(count(page)).toHaveText(ANY_COUNT)

  await page.getByRole('button', { name: 'Save a copy' }).click()
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: /CSV/ }).click()])

  expect(download.suggestedFilename()).toBe('audit_log_export.csv')
})

test('a portfolio manager is told the log is restricted, and the navigation does not offer it', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await openPage(page, '/system')
  await expect(page.getByRole('heading', { name: 'Health', exact: true, level: 1 })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Audit log' })).toHaveCount(0)

  await page.goto('/system/audit')

  await expect(page.getByRole('heading', { name: 'Your role does not include this page' })).toBeVisible()
  await expect(page.getByRole('table')).toHaveCount(0)
})
