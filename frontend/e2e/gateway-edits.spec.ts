import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, api, configVersion, login, tokenFor } from './utils'

// Edits of the agents' configuration, made on an agent, in Agents > Setup and in Settings, against a real backend: each
// is made on the version the page read, so one that lost a race says so and saves nothing; a save
// leaves one version, not two; skills are chosen from the shipped set; and an agent can be narrated.
// The races are arranged by answering the page's own request: the other editor's change is made at the
// moment the page's is sent, on the version both read, so there is no timing to hope for.

type Agent = { agent_id: string; enabled: boolean; skills: string[]; heartbeat_enabled: boolean; config_version_id: number }

const ADMIN = E2E_USERS.admin.email

async function agentsOf(token: string): Promise<Agent[]> {
  return (await api<Agent[]>(token, '/api/v1/agents')).body
}

/** The newest version's number. Versions are numbered in order, so one more than before is one new
 * version (the list itself stops at 100). */
async function newestVersion(token: string): Promise<number> {
  return (await api<{ id: number }[]>(token, '/api/v1/gateway/config/versions')).body[0].id
}

/** Puts an agent back as it was: its switch, heartbeat and skills. */
async function restore(token: string, before: Agent[], ids: string[]) {
  for (const id of ids) {
    const was = before.find((a) => a.agent_id === id)!
    const now = (await agentsOf(token)).find((a) => a.agent_id === id)!
    const patch: Record<string, unknown> = {}
    if (now.enabled !== was.enabled) patch.enabled = was.enabled
    if (now.heartbeat_enabled !== was.heartbeat_enabled) patch.heartbeat_enabled = was.heartbeat_enabled
    if (JSON.stringify([...now.skills].sort()) !== JSON.stringify([...was.skills].sort())) patch.skills = was.skills
    if (Object.keys(patch).length === 0) continue
    await api(token, `/api/v1/agents/${id}`, { method: 'PATCH', body: patch, headers: (await configVersion(token)).ifMatch })
  }
}

/** When the page sends a request matching `url`, another editor's change is made first, on the version
 * the page's own request names, so the page's request arrives after the config has moved on. */
async function otherEditorBeats(page: Page, token: string, url: string | RegExp, change: { agent: string; body: Record<string, unknown> }) {
  let beaten = false
  await page.route(url, async (route) => {
    if (route.request().method() === 'GET' || beaten) return route.fallback()
    beaten = true
    const ifMatch = route.request().headers()['if-match']
    const made = await api(token, `/api/v1/agents/${change.agent}`, { method: 'PATCH', body: change.body, headers: { 'If-Match': ifMatch } })
    expect(made.status).toBe(200)
    return route.fallback()
  })
}

/** Opens Agents > Setup on the configuration, as text. */
async function openText(page: Page) {
  await page.goto('/agents/setup?view=config')
  await page.getByRole('button', { name: 'As text' }).click()
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

test.describe('an edit that lost a race', () => {
  test('on an agent it saves nothing, says so, and the page shows what the other editor did', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/agents')
      await page.getByRole('button', { name: /^Market Analyst/ }).click()
      await page.getByRole('tab', { name: 'Settings' }).click()
      await otherEditorBeats(page, token, '**/api/v1/agents/market-analyst', { agent: 'news-agent', body: { enabled: false } })

      await page.getByRole('switch', { name: 'Switched on' }).click()

      await expect(page.getByRole('alert').filter({ hasText: 'nothing was saved' })).toBeVisible()
      // the page reloaded: the other editor's change is there, and this one is not
      await expect(page.getByRole('button', { name: /^News Agent/ })).toHaveAttribute('data-state', 'off')
      const after = await agentsOf(token)
      expect(after.find((a) => a.agent_id === 'market-analyst')!.enabled).toBe(true)
      expect(after.find((a) => a.agent_id === 'news-agent')!.enabled).toBe(false)
    } finally {
      await restore(token, before, ['market-analyst', 'news-agent'])
    }
  })

  test('in Settings, a change of which AI provider is asked first says so and keeps the order that is there', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    const orderOf = async () =>
      (await api<{ parsed: { infra: { llmProviders: { order: string[] } } } }>(token, '/api/v1/gateway/config')).body.parsed.infra.llmProviders.order
    const original = await orderOf()
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/settings/ai-models')
      await expect(page.getByTestId('model-order-row')).toHaveCount(original.length)
      await otherEditorBeats(page, token, '**/api/v1/gateway/llm-provider-order', { agent: 'news-agent', body: { enabled: false } })

      await page.getByTestId('model-order-row').nth(1).getByRole('button', { name: /^Move .* up$/ }).click()

      await expect(page.getByText('nothing was saved')).toBeVisible()
      expect(await orderOf()).toEqual(original)
    } finally {
      await restore(token, before, ['news-agent'])
    }
  })

  test('in the text of the configuration, a save on a stale version is refused, and the text and the version it saves on are then the current ones', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await openText(page)
      const editor = page.getByLabel('The configuration as text')
      await expect(editor).not.toHaveValue('')
      // another editor changes an agent while this one has the file open
      const { ifMatch } = await configVersion(token)
      await api(token, '/api/v1/agents/news-agent', { method: 'PATCH', body: { enabled: false }, headers: ifMatch })

      await page.getByRole('button', { name: 'Save and apply' }).click()

      await expect(page.getByText('nothing was saved')).toBeVisible()
      await expect(editor).toHaveValue(/"news-agent"/) // reloaded: it now holds the other editor's change

      // and saving again is not refused a second time
      await page.getByRole('button', { name: 'Save and apply' }).click()
      await expect(page.getByText('nothing was saved')).toHaveCount(0)
    } finally {
      await restore(token, before, ['news-agent'])
    }
  })
})

test.describe('saving', () => {
  test('a change made on an agent leaves one new version, and the watcher does not add a second', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/agents')
      await page.getByRole('button', { name: /^Market Analyst/ }).click()
      await page.getByRole('tab', { name: 'Settings' }).click()
      const versions = await newestVersion(token)

      await page.getByRole('switch', { name: 'Heartbeat' }).click()

      await expect(page.getByRole('status').filter({ hasText: 'Saved: heartbeat.' })).toBeVisible()
      expect(await newestVersion(token)).toBe(versions + 1)
      // the watcher notices the file the save wrote a moment later, and used to apply it again
      await page.waitForTimeout(4_000)
      expect(await newestVersion(token)).toBe(versions + 1)
    } finally {
      await restore(token, before, ['market-analyst'])
    }
  })

  test('the audit trail names the person who made the change', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/agents')
      await page.getByRole('button', { name: /^Market Analyst/ }).click()
      await page.getByRole('tab', { name: 'Settings' }).click()
      await page.getByRole('switch', { name: 'Heartbeat' }).click()
      await expect(page.getByRole('status').filter({ hasText: 'Saved: heartbeat.' })).toBeVisible()

      // the version this change made has an audit entry, and it names the administrator, not "cli"
      const version = await newestVersion(token)
      const audit = await api<{ actor: string }[]>(
        token,
        `/api/v1/audit/entries?action=agent_gateway.config_applied&entity_type=agent_config_version&entity_id=${version}`,
      )
      expect(audit.status).toBe(200)
      expect(audit.body.map((e) => e.actor)).toEqual([ADMIN])
    } finally {
      await restore(token, before, ['market-analyst'])
    }
  })

  test('which AI provider is asked first is changed with the keyboard-reachable buttons, as one change', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const orderOf = async () =>
      (await api<{ parsed: { infra: { llmProviders: { order: string[] } } } }>(token, '/api/v1/gateway/config')).body.parsed.infra.llmProviders.order
    const original = await orderOf()
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/settings/ai-models')
      await expect(page.getByTestId('model-order-row')).toHaveCount(original.length)
      const versions = await newestVersion(token)

      await page.getByTestId('model-order-row').nth(2).getByRole('button', { name: /^Move .* up$/ }).click()

      const swapped = [...original]
      ;[swapped[1], swapped[2]] = [swapped[2], swapped[1]]
      await expect.poll(orderOf).toEqual(swapped)
      expect(await newestVersion(token)).toBe(versions + 1)
    } finally {
      const { ifMatch } = await configVersion(token)
      await api(token, '/api/v1/gateway/llm-provider-order', { method: 'PUT', body: { order: original }, headers: ifMatch })
    }
  })

  test('text the app cannot run on is not applied, and the running configuration and the file are unchanged', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const { id } = await configVersion(token)
    await login(page, E2E_USERS.admin)
    await openText(page)
    await page.getByLabel('The configuration as text').fill('{ version: 1, infra: ')

    await page.getByRole('button', { name: 'Save and apply' }).click()

    await expect(page.getByText('That text was not applied')).toBeVisible()
    expect((await configVersion(token)).id).toBe(id)
  })

  test('putting an earlier version back asks first, and cancelling applies nothing', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      // a version older than the one running, so there is something to put back
      await api(token, '/api/v1/agents/market-analyst', {
        method: 'PATCH',
        body: { heartbeat_enabled: !before.find((a) => a.agent_id === 'market-analyst')!.heartbeat_enabled },
        headers: (await configVersion(token)).ifMatch,
      })
      const { id } = await configVersion(token)
      await login(page, E2E_USERS.admin)
      await page.goto('/agents/setup?view=config')

      await page.getByRole('button', { name: 'Put back' }).first().click()
      const dialog = page.getByRole('dialog', { name: /^Put back v\d+\?$/ })
      await expect(dialog).toContainText('applied again as a new version')
      await dialog.getByRole('button', { name: 'Cancel' }).click()

      await expect(dialog).toHaveCount(0)
      expect((await configVersion(token)).id).toBe(id)
    } finally {
      await restore(token, before, ['market-analyst'])
    }
  })
})

test.describe('skills', () => {
  test('a skill is chosen from the shipped set, described before it is granted, and revoked', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/agents')
      await page.getByRole('button', { name: /^Market Analyst/ }).click()
      await page.getByRole('tab', { name: 'Skills' }).click()

      await expect(page.getByPlaceholder('skill-id')).toHaveCount(0) // there is no box to type an id into
      const choose = page.getByLabel('Skill to give')
      await expect(choose).toBeVisible() // the next line reads it at once, drawn or not
      const options = await choose.locator('option').allInnerTexts()
      expect(options).toContain('Valuation')
      expect(options).not.toContain('Latest price') // held already
      expect(options.find((o) => o.startsWith('Option chain'))).toContain('(placeholder)')

      await choose.selectOption('valuation-read')
      await expect(page.getByText("Works out a share's trailing EPS")).toBeVisible()
      await page.getByRole('button', { name: 'Give the skill' }).click()

      await expect(page.getByRole('status').filter({ hasText: 'Saved: skills.' })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Take away Valuation' })).toBeVisible()
      await page.getByRole('button', { name: 'Take away Valuation' }).click()
      await expect(page.getByRole('button', { name: 'Take away Valuation' })).toHaveCount(0)
    } finally {
      await restore(token, before, ['market-analyst'])
    }
  })

  test('someone who may not edit sees the skills but no way to give or take one away', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await page.goto('/agents')
    await page.getByRole('button', { name: /^Market Analyst/ }).click()
    await page.getByRole('tab', { name: 'Skills' }).click()

    await expect(page.getByRole('region', { name: 'What it may use' })).toContainText('Latest price')
    await expect(page.getByLabel('Skill to give')).toHaveCount(0)
    await expect(page.getByRole('button', { name: /^Take away / })).toHaveCount(0)
  })

  test('Setup lists every shipped skill, marks the placeholders, and has no box for a made-up id', async ({ page }) => {
    await login(page, E2E_USERS.admin)
    await page.goto('/agents/setup')

    for (const skill of ['valuation-read', 'market-data-read', 'notification-send', 'option-chain-read', 'portfolio-status-read']) {
      await expect(page.getByTestId(`skill-${skill}`)).toBeVisible()
    }
    await expect(page.getByTestId('skill-option-chain-read')).toContainText('Placeholder')
    await expect(page.getByTestId('skill-notification-send')).toContainText('Sends messages')
    await expect(page.getByTestId('skill-valuation-read')).not.toContainText('Placeholder')
    await expect(page.getByRole('main').getByRole('textbox')).toHaveCount(0)
  })

  test('who may use a skill is switched agent by agent', async ({ page }) => {
    const token = await tokenFor(E2E_USERS.admin)
    const before = await agentsOf(token)
    try {
      await login(page, E2E_USERS.admin)
      await page.goto('/agents/setup')
      await page.getByRole('button', { name: 'Who may use Valuation' }).click()
      const dialog = page.getByRole('dialog', { name: 'Who may use Valuation' })
      const give = dialog.getByRole('switch', { name: 'Market Analyst' })
      await expect(give).not.toBeChecked()

      await give.click()

      await expect(give).toBeChecked()
      expect((await agentsOf(token)).find((a) => a.agent_id === 'market-analyst')!.skills).toContain('valuation-read')
    } finally {
      await restore(token, before, ['market-analyst'])
    }
  })
})

test.describe('what an agent is doing, in sentences', () => {
  test('is grouped, and says when it was written', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await page.goto('/agents')
    await page.getByRole('button', { name: /^Market Analyst/ }).click()

    await expect(page.getByText('Market Analyst is switched on.')).toBeVisible()
    await expect(page.getByText(/It may use \d+ skills?: /)).toBeVisible()
    await expect(page.getByText(/^From the app's own records, \d{1,2} \w{3} \d{4}, /)).toBeVisible()
    for (const heading of ['Settings', 'Heartbeat']) await expect(page.getByRole('region', { name: heading, exact: true })).toBeVisible()
    // Its decisions are listed under them, or the sentence that says it has none.
    await expect(page.getByRole('heading', { name: 'Its decisions this week' })).toBeVisible()
  })

  test('of an agent with no data source says it reports nothing rather than a made-up figure', async ({ page }) => {
    await login(page, E2E_USERS.auditor)
    await page.goto('/agents')
    await page.getByRole('button', { name: /^Macro/ }).click()

    await expect(page.getByText('What is missing', { exact: true })).toBeVisible()
    await expect(page.getByText(/reports nothing rather than a made-up figure/)).toBeVisible()
  })

  test('that cannot be loaded says so, with a way to try again', async ({ page }) => {
    await login(page, E2E_USERS.pm)
    await page.route('**/api/v1/agents/market-analyst/narration', (route) =>
      route.fulfill({
        status: 500,
        contentType: 'application/json',
        headers: { 'access-control-allow-origin': route.request().headers()['origin'] ?? '*', 'access-control-allow-credentials': 'true' },
        body: JSON.stringify({ detail: 'the recorder is down' }),
      }),
    )
    await page.goto('/agents')
    await page.getByRole('button', { name: /^Market Analyst/ }).click()

    const notice = page.getByRole('alert').filter({ hasText: 'Could not load the narration: the recorder is down' })
    await expect(notice).toBeVisible()
    await expect(notice.getByRole('button', { name: 'Try again' })).toBeVisible()
  })
})
