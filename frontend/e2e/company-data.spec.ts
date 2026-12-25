import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// A stock's Results say plainly that nothing has been fetched: this test backend never calls NSE. The
// economic dates beside them are in settings-calendars.spec.ts.

test('the results of a stock say what has been fetched and where it comes from', async ({ page }) => {
  await login(page, E2E_USERS.auditor)
  await page.goto('/markets/stock?symbol=INFY&view=results')

  const tab = page.getByTestId('fundamentals')
  await expect(tab.getByTestId('fundamentals-fetch')).toContainText('Company results: not fetched yet.')
  await expect(tab.getByTestId('fundamentals-fetch')).toContainText('integrated filing on NSE')
  await page.screenshot({ path: 'test-results/fundamentals-tab.png', fullPage: true })
})
