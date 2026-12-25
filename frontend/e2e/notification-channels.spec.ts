import { expect, test } from '@playwright/test'
import { E2E_USERS, login, API_BASE_URL, tokenFor } from './utils'

// Settings > Alerts: a disconnect or a tick that the server refuses must say so. These calls used to
// have no error handling at all: a refusal (the channel already gone in another tab, a server error)
// surfaced as an unhandled rejection and a page that silently kept showing the old state, and a failed
// tick stayed ticked as if it had been saved.
//
// Saving a webhook only stores it (nothing is sent), so a Slack channel can be
// configured through the API without any network access. The failures themselves
// are forced by intercepting the request: this is about how the page reacts.

const WEBHOOK = 'https://hooks.slack.com/services/T000/B000/e2e-not-a-real-webhook'

async function adminToken(): Promise<string> {
  return tokenFor(E2E_USERS.admin)
}

async function configureSlack(token: string) {
  const res = await fetch(`${API_BASE_URL}/api/v1/notification-channels/slack`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ webhook_url: WEBHOOK }),
  })
  expect(res.status).toBe(204)
}

async function removeSlack(token: string) {
  await fetch(`${API_BASE_URL}/api/v1/notification-channels/slack`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  })
}

const slack = (page: import('@playwright/test').Page) => page.getByRole('region', { name: 'Slack', exact: true })

/** Disconnecting is folded away: nobody meets it while ticking what a channel is told. */
async function disconnect(page: import('@playwright/test').Page) {
  await slack(page).getByText('Connect it again, or remove it').click()
  await slack(page).getByRole('button', { name: 'Disconnect Slack' }).click()
  return page.getByRole('dialog', { name: 'Disconnect Slack?' })
}

test('a disconnect the server refuses says why', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')
    await page.route('**/api/v1/notification-channels/slack', async (route) => {
      if (route.request().method() === 'DELETE') {
        await route.fulfill({
          status: 404,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'the slack channel is not configured' }),
        })
      } else {
        await route.continue()
      }
    })

    const dialog = await disconnect(page)
    await dialog.getByRole('button', { name: 'Disconnect', exact: true }).click()

    // the refusal stays in the confirmation, with the server's reason
    await expect(dialog.getByRole('alert')).toHaveText('the slack channel is not configured')
  } finally {
    await removeSlack(token)
  }
})

test('a tick that could not be saved is taken back, and the page says so', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')
    const tick = slack(page).getByRole('checkbox', { name: 'The kill switch trips' })
    await expect(tick).not.toBeChecked()
    await page.route('**/api/v1/notification-channels/slack', async (route) => {
      // A tick saves with PATCH (settings only, no secret can travel with it).
      if (route.request().method() === 'PATCH') {
        await route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: 'boom' }) })
      } else {
        await route.continue()
      }
    })

    await tick.click()

    await expect(slack(page).getByRole('alert')).toBeVisible()
    // Not left showing a change that was never saved.
    await expect(tick).not.toBeChecked()
  } finally {
    await removeSlack(token)
  }
})

test('a channel can be told when the app needs you, beside everything else it can be told', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')
    await expect(slack(page).getByRole('group', { name: 'What it is told' }).locator('label')).toHaveText([
      'Trades: entries, exits and big moves',
      'The day’s plan and news',
      'The day’s summary',
      'Daily and weekly reports',
      'A live trade waiting for your yes',
      'Something in the app needs you',
      'The kill switch trips',
      'Something waits for a sign-off',
      'A go-live check passes',
      'Screener alerts',
    ])

    const tick = slack(page).getByRole('checkbox', { name: 'Something in the app needs you' })
    await tick.click()

    await expect(tick).toBeChecked()
    await expect(page.getByTestId('engine-alert-channels')).toHaveText('It tells Slack.')
    await expect
      .poll(async () => {
        const res = await fetch(`${API_BASE_URL}/api/v1/notification-channels`, {
          headers: { Authorization: `Bearer ${token}` },
        })
        const channels = (await res.json()) as { channel: string; alert_levels: string[] }[]
        return channels.find((c) => c.channel === 'slack')?.alert_levels
      })
      .toEqual(['engine'])
  } finally {
    await removeSlack(token)
  }
})

test('a tick is saved without losing the channel', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')
    await slack(page).getByRole('checkbox', { name: 'The day’s summary' }).click()

    await expect
      .poll(async () => {
        const res = await fetch(`${API_BASE_URL}/api/v1/notification-channels`, {
          headers: { Authorization: `Bearer ${token}` },
        })
        const channels = (await res.json()) as { channel: string; configured: boolean; alert_levels: string[] }[]
        const slack = channels.find((c) => c.channel === 'slack')
        return slack ? { configured: slack.configured, levels: slack.alert_levels.length } : null
      })
      .toEqual({ configured: true, levels: 1 })
  } finally {
    await removeSlack(token)
  }
})

test('a disconnect asks first, names the channel, and cancelling keeps it', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')

    const dialog = await disconnect(page)
    await expect(dialog).toContainText('Alerts stop going to Slack')
    await dialog.getByRole('button', { name: 'Cancel' }).click()

    await expect(dialog).toHaveCount(0)
    await expect(slack(page).getByRole('button', { name: 'Disconnect Slack' })).toBeVisible() // still connected
    const status = await fetch(`${API_BASE_URL}/api/v1/notification-channels`, { headers: { Authorization: `Bearer ${token}` } })
    const channels = (await status.json()) as { channel: string; configured: boolean }[]
    expect(channels.find((c) => c.channel === 'slack')?.configured).toBe(true)
  } finally {
    await removeSlack(token)
  }
})

test('confirming a disconnect removes the channel', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')

    const dialog = await disconnect(page)
    await dialog.getByRole('button', { name: 'Disconnect', exact: true }).click()

    await expect(slack(page)).toContainText('Not set up.')
    await expect(slack(page).getByRole('button', { name: 'Set up Slack' })).toBeVisible()
  } finally {
    await removeSlack(token)
  }
})

test('a channel can be paused and resumed without losing what it is told', async ({ page }) => {
  const token = await adminToken()
  await removeSlack(token)
  await configureSlack(token)
  try {
    await login(page, E2E_USERS.admin)
    await page.goto('/settings/alerts')
    const on = slack(page).getByRole('switch', { name: 'Send alerts to Slack' })
    await slack(page).getByRole('checkbox', { name: 'The day’s summary' }).click()
    await on.click()
    await expect(on).not.toBeChecked()
    await expect(slack(page)).toContainText('Paused: it is told nothing.')
    await expect(slack(page).getByRole('checkbox', { name: 'The day’s summary' })).toBeChecked()
    await on.click()
    await expect(on).toBeChecked()
  } finally {
    await removeSlack(token)
  }
})

test('a channel is set up a step at a time, and nothing can be saved before it has an address', async ({ page }) => {
  await removeSlack(await adminToken())
  await login(page, E2E_USERS.admin)
  await page.goto('/settings/alerts')

  await slack(page).getByRole('button', { name: 'Set up Slack' }).click()
  await expect(slack(page).getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
  await expect(slack(page).getByRole('button', { name: 'Send a test message' })).toBeDisabled()
  await slack(page).getByLabel('Webhook address').fill(WEBHOOK)
  await expect(slack(page).getByRole('button', { name: 'Save', exact: true })).toBeEnabled()
})
