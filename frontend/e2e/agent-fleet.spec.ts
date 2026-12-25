import { expect, test } from '@playwright/test'
import { E2E_USERS, api, configVersion, login, tokenFor } from './utils'

// Agents > Team: who does what, one agent's own page beside the list, and who may change an agent. Editing an identity
// writes the gateway config file, so a spec that changes one puts it back.

type Agent = { agent_id: string; display_name: string; emoji: string | null }

async function ceo(token: string): Promise<Agent> {
  const { body } = await api<Agent[]>(token, '/api/v1/agents')
  return body.find((agent) => agent.agent_id === 'ceo-agent')!
}

test('everyone is listed, a search narrows it, and an agent opens beside the list', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/agents')

  await expect(page.getByRole('heading', { name: 'Team', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Who does what' }).locator('.agent-row').first()).toBeVisible()

  await page.getByLabel('Find an agent').fill('market analyst')
  await expect(page.getByRole('button', { name: /^Market Analyst/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /^News Agent/ })).toHaveCount(0) // filtered out

  await page.getByRole('button', { name: /^Market Analyst/ }).click()
  await expect(page.getByRole('heading', { name: 'Market Analyst', level: 2 })).toBeVisible()
  await expect(page).toHaveURL(/agent=market-analyst/) // so the page can be linked to
})

test('an agent opens at the click, so the next click cannot land on the one before', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.goto('/agents')
  await expect(page.getByRole('button', { name: /^Market Analyst/ })).toBeVisible()

  // Two clicks as quick as a script can make them: the agent, then its Settings tab.
  const opened = await page.evaluate(async () => {
    const named = (all: string, name: string) => [...document.querySelectorAll<HTMLElement>(all)].find((one) => one.textContent?.includes(name))!
    named('.agent-row', 'Market Analyst').click()
    await new Promise((done) => setTimeout(done, 0))
    const name = document.querySelector('.agent-detail h2')?.textContent
    named('.agent-detail [role="tab"]', 'Settings').click()
    return name
  })

  expect(opened).toBe('Market Analyst')
  await expect(page).toHaveURL(/agent=market-analyst/)
  await expect(page.getByRole('region', { name: 'Market Analyst' }).getByRole('tab', { name: 'Settings' })).toHaveAttribute('aria-selected', 'true')

  // The search box opens another one on this same page.
  await page.getByRole('banner').getByRole('button', { name: /Search/ }).click()
  await page.getByRole('dialog', { name: 'Search' }).getByLabel('Search pages, stocks, agents and settings').fill('Risk Manager')
  await page.getByRole('dialog', { name: 'Search' }).getByText('Risk Manager', { exact: true }).click()
  await expect(page).toHaveURL(/agent=risk-manager/)
  await expect(page.getByRole('region', { name: 'Risk Manager', exact: true })).toBeVisible()
})

test('what there is to know about an agent is a tab list with a keyboard', async ({ page }) => {
  await login(page, E2E_USERS.pm)
  await page.goto('/agents')
  await expect(page.getByRole('tablist', { name: /^About / })).toBeVisible()

  const work = page.getByRole('tab', { name: 'Work' })
  await expect(work).toHaveAttribute('aria-selected', 'true')
  await work.focus()
  await page.keyboard.press('ArrowRight')

  await expect(page.getByRole('tab', { name: 'Skills' })).toHaveAttribute('aria-selected', 'true')
  await expect(work).toHaveAttribute('aria-selected', 'false')
})

test('only an administrator can edit an identity, and a cleared field stays cleared', async ({ page }) => {
  const adminToken = await tokenFor(E2E_USERS.admin)
  const before = await ceo(adminToken)

  // A portfolio manager sees the fields but cannot change them.
  await login(page, E2E_USERS.pm)
  await page.goto('/agents')
  await page.getByRole('button', { name: /^CEO Agent/ }).click()
  await page.getByRole('tab', { name: 'Settings' }).click()
  await expect(page.getByLabel('Emoji')).toBeDisabled()
  await expect(page.getByRole('switch', { name: 'Heartbeat' })).toBeDisabled()
  await expect(page.getByText('Only an administrator can change these settings.')).toBeVisible()

  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/agents')
    await page.getByRole('button', { name: /^CEO Agent/ }).click()
    await page.getByRole('tab', { name: 'Settings' }).click()

    await page.getByLabel('Emoji').fill('🧪')
    await page.getByRole('button', { name: 'Save identity' }).click()
    await expect.poll(async () => (await ceo(adminToken)).emoji).toBe('🧪')

    // Clearing a field used to be ignored: the empty value was left out of the request.
    await page.getByLabel('Emoji').fill('')
    await page.getByRole('button', { name: 'Save identity' }).click()
    await expect.poll(async () => (await ceo(adminToken)).emoji || '').toBe('')
  } finally {
    await api(adminToken, '/api/v1/agents/ceo-agent/identity', {
      method: 'PUT',
      body: { name: before.display_name, emoji: before.emoji ?? '' },
      headers: (await configVersion(adminToken)).ifMatch,
    })
  }
})

test('a prompt version is read in full before it is activated', async ({ page }) => {
  const adminToken = await tokenFor(E2E_USERS.admin)
  const content = `E2E prompt draft ${Date.now()}: answer plainly and cite the source`
  const created = await api<{ id: string }>(adminToken, '/api/v1/agents/market-analyst/prompt-versions', {
    method: 'POST',
    body: { content },
  })
  expect(created.status).toBe(201)

  await login(page, E2E_USERS.admin)
  await page.goto('/agents')
  await page.getByRole('button', { name: /^Market Analyst/ }).click()
  await page.getByRole('tab', { name: 'Prompt' }).click()

  await page.getByRole('button', { name: 'Review and activate' }).first().click()
  const dialog = page.getByRole('dialog', { name: /^Activate version / })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText(content)).toBeVisible() // the prompt itself is on screen

  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toHaveCount(0)
  const { body: versions } = await api<{ id: string; status: string }[]>(adminToken, '/api/v1/agents/market-analyst/prompt-versions')
  expect(versions.find((version) => version.id === created.body.id)?.status).not.toBe('active') // cancelling activated nothing
})
