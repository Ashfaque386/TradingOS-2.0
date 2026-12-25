// The pages of Settings: what each is called, the group it is in, and what a person might type to find
// it. The names are the server's too (SETTINGS_PAGES in backend/src/core/operator_settings.py, checked by
// tests/test_settings_pages.py), because its messages send people to them: "Settings > Backups".

const PAGES = {
  'trading-desk': { label: 'Trading desk', group: 'Trading', keywords: 'operating values capital trades a day playbooks futures options stop target expected r live paper' },
  'risk-limits': { label: 'Risk limits', group: 'Trading', keywords: 'loss position size drawdown exposure two person kill switch drill' },
  'nse-calendar': { label: 'NSE calendar', group: 'Market data', keywords: 'holidays market shut closed muhurat special session' },
  'economic-calendar': { label: 'Economic calendar', group: 'Market data', keywords: 'macro calendar rbi cpi iip gdp mospi inflation dates' },
  'fo-stocks': { label: 'F&O stocks', group: 'Market data', keywords: 'f&o universe lot size sectors list futures options' },
  screener: { label: 'Screener', group: 'Market data', keywords: 'boards price feed streaming alerts snapshots' },
  brokers: { label: 'Brokers', group: 'Connections', keywords: 'broker config zerodha upstox kite sign in token login api key' },
  'ai-models': { label: 'AI models', group: 'Connections', keywords: 'llm providers keys openai anthropic gemini ollama fallback order' },
  alerts: { label: 'Alerts', group: 'Connections', keywords: 'notification channels telegram discord slack test message' },
  users: { label: 'Users', group: 'Safety', keywords: 'accounts roles password lock' },
  security: { label: 'Security', group: 'Safety', keywords: 'signing key encryption sign-in lockout' },
  backups: { label: 'Backups', group: 'Safety', keywords: 'system database restore copy onedrive data lake delete' },
} as const

/** How this browser shows the app: nothing the server keeps, so its messages never send anyone there. */
const APPEARANCE = { label: 'Appearance', group: null, keywords: 'theme colours dark light midnight espresso contrast animations' }

export type SettingsPage = keyof typeof PAGES | 'appearance'

export const SETTINGS_PAGES: Record<SettingsPage, { label: string; group: string | null; keywords: string }> = { ...PAGES, appearance: APPEARANCE }
export const PAGE_IDS = Object.keys(SETTINGS_PAGES) as SettingsPage[]

/** The menu: the pages under their groups, Appearance on its own at the end. */
export const SETTINGS_MENU: { group: string | null; pages: SettingsPage[] }[] = PAGE_IDS.reduce<{ group: string | null; pages: SettingsPage[] }[]>((menu, id) => {
  const { group } = SETTINGS_PAGES[id]
  const last = menu.at(-1)
  if (last && last.group === group) last.pages.push(id)
  else menu.push({ group, pages: [id] })
  return menu
}, [])

/** A page's address: Settings opens on the first one. */
export function settingsHref(page: SettingsPage): string {
  return page === 'trading-desk' ? '/settings' : `/settings/${page}`
}

export function isSettingsPage(value: string): value is SettingsPage {
  return Object.hasOwn(SETTINGS_PAGES, value)
}

/** The page an address is on. */
export function pageAt(pathname: string): SettingsPage {
  const name = pathname.replace(/^\/settings\/?/, '')
  return isSettingsPage(name) ? name : 'trading-desk'
}

/** The pages whose name or other words hold every word typed. */
export function pagesMatching(text: string): SettingsPage[] {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean)
  if (words.length === 0) return []
  return PAGE_IDS.filter((id) => {
    const { label, keywords } = SETTINGS_PAGES[id]
    const about = `${label} ${keywords}`.toLowerCase()
    return words.every((word) => about.includes(word))
  })
}

/** The page a server message names ("Settings > Backups > Back up now"), to link to; null for one this
 * app does not know. "Risk" is the go-live check's word for the two-person limits. */
export function placeOf(where: string): { label: string; href: string } | null {
  const [first, name] = where.split(' > ')
  const label = first === 'Risk' ? 'Risk limits' : first === 'Settings' ? name : null
  const page = PAGE_IDS.find((id) => SETTINGS_PAGES[id].label === label)
  return page ? { label: SETTINGS_PAGES[page].label, href: settingsHref(page) } : null
}
