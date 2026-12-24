// Which Settings section is open, kept in the address (`/settings?section=llm`) so a reload, a bookmark
// or a link lands on the same one. Anything in the address that is not a section is ignored.

export const SECTION_IDS = ['gateway', 'llm', 'broker', 'notifications', 'skills', 'risk', 'users', 'security', 'operating', 'holidays', 'universe', 'macro', 'backups'] as const
export type SectionId = (typeof SECTION_IDS)[number]

/** The section named in `?section=`, or null when it names none the page has. */
export function sectionFromQuery(search: string): SectionId | null {
  const value = new URLSearchParams(search).get('section')
  return (SECTION_IDS as readonly string[]).includes(value ?? '') ? (value as SectionId) : null
}

/** The address for a section: the bare page for the one it opens on. */
export function sectionToUrl(section: SectionId): string {
  return section === 'gateway' ? '/settings' : `/settings?section=${section}`
}

/** What each section is called and what a person might type to find it (the search box). */
export const SECTION_WORDS: Record<SectionId, { label: string; keywords: string }> = {
  gateway: { label: 'Agent Gateway Config', keywords: 'agents defaults versions history rollback' },
  llm: { label: 'LLM Providers', keywords: 'ai models keys openai anthropic gemini fallback' },
  broker: { label: 'Broker Config', keywords: 'zerodha upstox kite sign in token login' },
  notifications: { label: 'Notification Channels', keywords: 'alerts telegram discord slack test message' },
  skills: { label: 'Skill Marketplace', keywords: 'tools agents grant' },
  risk: { label: 'Risk Limits', keywords: 'loss position size drawdown exposure two person' },
  users: { label: 'Users', keywords: 'accounts roles password lock' },
  security: { label: 'Security', keywords: 'signing key encryption sign-in lockout' },
  operating: { label: 'Operating values', keywords: 'trading desk capital trades a day playbooks futures options stop target expected r' },
  holidays: { label: 'NSE holidays', keywords: 'market shut calendar muhurat special session' },
  universe: { label: 'F&O universe', keywords: 'stocks lot size sectors list' },
  macro: { label: 'Macro calendar', keywords: 'rbi cpi iip gdp economic dates' },
  backups: { label: 'System and backups', keywords: 'database restore copy onedrive data lake' },
}
