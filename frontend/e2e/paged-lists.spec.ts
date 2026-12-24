import { expect, test } from '@playwright/test'
import { E2E_USERS, api, login, parseSeedOutput, runSeedScript, tokenFor } from './utils'

// The heavy lists are read a page at a time: the instrument master behind Market Analysis answers the
// rows of one page and how many there are in all. The rows are written directly: see
// backend/scripts/seed_e2e_instruments.py.

test.describe('the instrument master', () => {
  test('the symbol list is the first page of the master with the total, and what is typed narrows it on the server', async ({ page }) => {
    const seeded = parseSeedOutput(runSeedScript('seed_e2e_instruments.py'))
    await login(page, E2E_USERS.pm)
    await page.goto('/markets/analysis?tab=technical')

    await expect(page.getByText(/Showing the first 50 of [\d,]+ symbols/)).toBeVisible()
    await expect(page.locator('.symbol-chip')).toHaveCount(50)

    const asked = page.waitForRequest((r) => r.url().includes('/market-data/instruments') && r.url().includes(`q=${seeded.equity_prefix}`))
    await page.getByLabel('Search symbol').fill(seeded.equity_prefix)
    await asked
    await expect(page.getByText(/Showing the first 50 of 130 symbols/)).toBeVisible()

    await page.getByLabel('Search symbol').fill(`${seeded.equity_prefix}007`)
    await expect(page.locator('.symbol-chip')).toHaveCount(1)
    await expect(page.getByText(/Showing the first/)).toHaveCount(0)
    await page.locator('.symbol-chip').click()
    await expect(page).toHaveURL(new RegExp(`symbol=${seeded.equity_prefix}007`))
  })

  test('a search is by any part of the symbol, in any case', async ({ page }) => {
    const seeded = parseSeedOutput(runSeedScript('seed_e2e_instruments.py'))
    await login(page, E2E_USERS.pm)
    await page.goto('/markets/analysis?tab=freshness')

    await page.getByLabel('Search symbol').fill(`${seeded.equity_prefix.toLowerCase()}12`)

    // 120 to 129 (and the chip that opens what was typed, which is not a symbol in the master)
    await expect(page.locator('.symbol-chip').filter({ hasNotText: 'not in the instrument list' })).toHaveCount(10)
  })

  test('an underlying\'s option contracts are shown a page at a time, and the underlyings are listed by name', async ({ page }) => {
    const seeded = parseSeedOutput(runSeedScript('seed_e2e_instruments.py'))
    await login(page, E2E_USERS.pm)
    await page.goto('/markets/analysis?tab=chain')

    await page.getByLabel('Underlying').selectOption(seeded.underlying)

    const pager = page.getByRole('navigation', { name: 'contracts pages' })
    await expect(pager).toContainText('Showing 1–100 of 120 contracts')
    await expect(page.locator('.option-chain-table').last().locator('tbody tr')).toHaveCount(100)
    await pager.getByRole('button', { name: 'Next page' }).click()
    await expect(pager).toContainText('Showing 101–120 of 120 contracts')
    await expect(page.locator('.option-chain-table').last().locator('tbody tr')).toHaveCount(20)
  })

  test('the underlyings with options are an answer of their own, not found by reading every contract', async () => {
    const seeded = parseSeedOutput(runSeedScript('seed_e2e_instruments.py'))
    const token = await tokenFor(E2E_USERS.pm)

    const underlyings = await api<string[]>(token, '/api/v1/market-data/option-underlyings')

    expect(underlyings.body).toContain(seeded.underlying)
    expect([...underlyings.body].sort()).toEqual(underlyings.body)
  })
})
