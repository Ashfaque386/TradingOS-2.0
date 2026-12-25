import type { Page } from '@playwright/test'
import { DATA_TABS } from '../lib/analysis-view'
import { NAV_TARGETS, sectionLabel, targetFor } from '../lib/nav'
import { SECTION_IDS, sectionToUrl } from '../lib/settings-view'
import { STOCK_TABS } from '../lib/stock-view'
import { DARK_THEME_KEY, MODE_KEY } from '../lib/theme'
import { parseSeedOutput, runSeedScript } from './utils'

// The pages and themes the layout and contrast specs go through, taken from the menu itself, so a new
// page is checked without anyone adding it to a list.

export const PAGES: readonly string[] = [
  ...NAV_TARGETS.map((target) => target.href),
  ...SECTION_IDS.map((id) => sectionToUrl(id)).filter((address) => address !== '/settings'),
]

const SEED_ENV = { TRADINGOS_E2E_SEED: '1' }

/**
 * Seeds a screened session and daily prices, and gives the addresses that show them: each part of a
 * chosen stock, and each view of the Data page. `PAGES` alone would open Stock with no stock chosen.
 */
export function fillPages(): string[] {
  const bars = parseSeedOutput(runSeedScript('seed_e2e_recent_bars.py'))
  runSeedScript('seed_e2e_screener.py', [], SEED_ENV)
  return [
    ...STOCK_TABS.map((tab) => `/markets/stock?symbol=${tab === 'indicators' ? bars.symbol : 'E2EUPA'}&view=${tab}`),
    ...DATA_TABS.slice(1).map((tab) => `/markets/analysis?tab=${tab}`),
  ]
}

/** Takes the made-up stocks away again, so no later spec meets them. */
export function emptyPages() {
  runSeedScript('seed_e2e_screener.py', ['--remove'], SEED_ENV)
}

export const THEMES = ['midnight', 'espresso', 'light', 'contrast'] as const
export type ThemeName = (typeof THEMES)[number]

/** Saves a theme as the theme menu does; the next page opened is drawn in it. */
export async function setTheme(page: Page, theme: ThemeName) {
  await page.evaluate(
    ({ theme, modeKey, darkKey }) => {
      localStorage.setItem(modeKey, theme === 'light' ? 'light' : 'dark')
      if (theme !== 'light') localStorage.setItem(darkKey, theme)
    },
    { theme, modeKey: MODE_KEY, darkKey: DARK_THEME_KEY },
  )
}

export const themeOf = (page: Page) => page.evaluate(() => document.documentElement.getAttribute('data-theme'))

/** Opens a page as a person does: its section in the main menu, then its tab. */
export async function openPage(page: Page, address: string) {
  const target = targetFor(address)!
  await page.getByRole('navigation', { name: 'Main menu' }).getByRole('link', { name: sectionLabel(target.section), exact: true }).click()
  if (NAV_TARGETS.find((entry) => entry.section === target.section)!.href !== target.href) {
    await page.getByRole('navigation', { name: 'Pages in this section' }).getByRole('link', { name: target.label, exact: true }).click()
  }
  await page.waitForURL((url) => url.pathname === address)
}
