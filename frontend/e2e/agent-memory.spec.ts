import { type Page, expect, test } from '@playwright/test'
import { E2E_USERS, login, API_BASE_URL, tokenFor } from './utils'

// What the agents remember (Agents > Memory). The test image and CI have a Qdrant server and the
// app's built-in model, so the live add / search / delete flow runs there. A backend without them
// must show the honest "unavailable" state with its own reason -- not an empty search box that would
// pretend to work. Which one applies is read from the API, so the spec is truthful in either.

type MemoryStatus = {
  available: boolean
  reason: string | null
  embedding_provider: string | null
  embedding_model: string | null
  writes_with: string | null
  collections: { kind: string; exists: boolean; count: number }[]
}

async function memoryStatus(): Promise<MemoryStatus> {
  const token = await tokenFor(E2E_USERS.admin)
  const res = await fetch(`${API_BASE_URL}/api/v1/memory/status`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(res.ok).toBe(true)
  return (await res.json()) as MemoryStatus
}

const memory = (page: Page) => page.getByRole('region', { name: 'What they remember' })
const settingsForm = (page: Page) => page.getByRole('form', { name: 'Memory settings' })

test('the page says whether memory is really on, and why when it is off', async ({ page }) => {
  const status = await memoryStatus()
  await login(page, E2E_USERS.admin)
  await page.goto('/agents/memory')

  if (status.available) {
    await expect(memory(page).getByLabel('Search the memory')).toBeVisible()
  } else {
    const off = page.getByRole('region', { name: 'Memory is off' })
    // The backend's own reason, verbatim -- it names the setting to fix.
    await expect(off.getByRole('status')).toContainText(status.reason ?? '')
    // No controls that could only fail.
    await expect(page.getByLabel('Search the memory')).toHaveCount(0)
    await expect(page.getByLabel('Note', { exact: true })).toHaveCount(0)
  }
})

test('an admin can save the embedding choice, it persists across a reload, and can be reset', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/agents/memory')
  const form = settingsForm(page)
  await expect(form).toBeVisible()

  // The dev server can re-render this page while a route finishes compiling, which would drop what was
  // typed -- before the Save button is checked, or in the moment between the check and the click (CI
  // runs 86 and 93). So typing, checking and saving are one attempt, and a form found emptied at any of
  // the three steps costs another attempt, not the test's whole timeout. The click gets a short timeout
  // of its own for that reason: a disabled button means the values are gone, so type them again.
  await expect(async () => {
    await form.getByLabel('Provider').selectOption('ollama')
    await form.getByLabel('Model').fill('nomic-embed-text')
    await expect(form.getByRole('button', { name: 'Save' })).toBeEnabled({ timeout: 2_000 })
    await form.getByRole('button', { name: 'Save' }).click({ timeout: 3_000 })
  }).toPass({ timeout: 30_000 })
  await expect(form.getByText(/Saved by e2e\.admin@example\.com/)).toBeVisible()

  // Stored server-side (the database), not in the page: a reload shows it.
  await page.reload()
  await expect(form.getByLabel('Model')).toHaveValue('nomic-embed-text')

  await form.getByRole('button', { name: 'Go back to the default' }).click()
  await expect(form.getByText(/Saved by/)).toHaveCount(0)
})

test('the page says which AI writes and which one finds notes', async ({ page }) => {
  const status = await memoryStatus()
  await login(page, E2E_USERS.pm)
  await page.goto('/agents/memory')

  const panel = page.getByRole('region', { name: 'Which AI does what' })
  await expect(panel).toContainText('Thinks and writes')
  await expect(panel).toContainText(status.writes_with ?? 'None set up')
  await expect(panel).toContainText('Finds similar notes')
  await expect(panel).toContainText(status.embedding_model ?? 'None')
  await expect(panel).toContainText('DeepSeek and Claude do not offer that kind')
})

test('with nothing chosen the built-in model is the one offered', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/agents/memory')
  const form = settingsForm(page)
  await expect(form.getByLabel('Provider')).toHaveValue('built-in')
  await expect(form.getByLabel('Model')).toHaveValue('bge-small-en-v1.5')
  await expect(form.getByText('It is part of the app: no other program, no key and no internet.')).toBeVisible()
  await expect(async () => {
    await form.getByLabel('Provider').selectOption('ollama')
    await expect(form.getByLabel('Model')).toHaveValue('')
    await expect(form.getByRole('button', { name: 'Save' })).toBeDisabled()
  }).toPass({ timeout: 30_000 })
})

test('a chosen model that does not answer is covered by the built-in one, and the page says so', async ({ page }) => {
  test.skip(!(await memoryStatus()).available, 'no Qdrant + built-in model in this environment')
  const token = await tokenFor(E2E_USERS.admin)
  const headers = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }
  const saved = await fetch(`${API_BASE_URL}/api/v1/memory/settings`, {
    method: 'PUT', headers, body: JSON.stringify({ provider: 'ollama', model: 'no-such-model' }),
  })
  expect(saved.ok).toBe(true)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/agents/memory')
    const panel = page.getByRole('region', { name: 'Which AI does what' })
    await expect(panel).toContainText('Built-in backup (bge-small-en-v1.5)')
    await expect(panel.getByRole('status')).toContainText('Ollama is not answering, so the built-in model is doing its job')
    await expect(memory(page).getByLabel('Search the memory')).toBeVisible() // still on
  } finally {
    await fetch(`${API_BASE_URL}/api/v1/memory/settings`, { method: 'DELETE', headers })
  }
})

test('only an admin sees the embedding settings form', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/agents/memory')
  await expect(page.getByRole('region', { name: /^(Memory is off|What they remember)$/ })).toBeVisible()
  await expect(settingsForm(page)).toHaveCount(0)
})

test('with memory online: add a note, find it by search, delete it', async ({ page }) => {
  test.skip(!(await memoryStatus()).available, 'no Qdrant + embedding provider in this environment')

  const note = `E2E memory note ${Date.now()}: momentum fails in sideways markets`
  await login(page, E2E_USERS.admin)
  await page.goto('/agents/memory')

  const newMemory = page.getByLabel('Note', { exact: true })
  await newMemory.fill(note)
  await page.getByRole('button', { name: 'Remember it' }).click()
  // The page clears the field only once the memory has actually been stored
  // (embedded + written), so wait for that before searching -- otherwise the
  // search can run before the write lands and honestly find nothing.
  await expect(newMemory).toHaveValue('')

  await memory(page).getByLabel('Search the memory').fill('momentum sideways markets')
  await memory(page).getByRole('button', { name: 'Search' }).click()
  const row = memory(page).locator('[data-memory-kind]').filter({ hasText: note })
  await expect(row).toBeVisible({ timeout: 15_000 })

  await row.getByRole('button', { name: 'Delete this memory' }).click()
  await expect(row).toHaveCount(0)
})

test('with memory online: a read-only role can search but not add or delete', async ({ page }) => {
  test.skip(!(await memoryStatus()).available, 'no Qdrant + embedding provider in this environment')

  await login(page, E2E_USERS.risk)
  await page.goto('/agents/memory')

  await expect(memory(page).getByLabel('Search the memory')).toBeVisible()
  await expect(page.getByLabel('Note', { exact: true })).toHaveCount(0)
})

