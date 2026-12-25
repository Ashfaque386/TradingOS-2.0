/**
 * Saving the browser's preferences without trusting it to: storage can be missing or throw (private
 * windows, blocked site data). They are read before the page is drawn, by the script in lib/theme.ts.
 */
type Store = Pick<Storage, 'setItem'>

function browserStore(): Store | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage
  } catch {
    return null
  }
}

export function writeSetting(key: string, value: string | boolean, store: Store | null = browserStore()): void {
  try {
    store?.setItem(key, String(value))
  } catch {
    // not saved: the choice still applies for this visit
  }
}
