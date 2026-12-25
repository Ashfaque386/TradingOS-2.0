// Settings: the F&O list and the operating values.
import { apiDelete, apiGet, apiPost, apiPut } from './client'

// ---- The F&O stocks: NSE's list of F&O underlyings, their lot sizes and sectors ----
export type FoUnderlying = {
  symbol: string
  kind: 'index' | 'stock'
  name: string
  lot_size: number | null
  // The contract month the lot size is for, e.g. "DEC-26"
  lot_month: string | null
  // null: an index, or a stock the sector file does not list (unclassified, never guessed)
  sector: string | null
  sector_source: string | null
  sector_as_of: string | null
  first_seen: string
  last_seen: string
}
export type FoCrossCheck = { source: string; agrees: boolean; missing_there: string[]; only_there: string[] }
/** What the last refresh that changed the list did. */
export type FoListChange = { at: string; added: string[]; dropped: string[]; lots: { symbol: string; before: number; after: number }[] }
export type FoUniverse = {
  loaded: boolean
  // Said when nothing is loaded, or the last refresh failed: never a guess
  notice: string | null
  fetch: 'on' | 'off'
  list_source: string | null
  list_as_of: string | null
  list_error: string | null
  sectors_source: string | null
  sectors_as_of: string | null
  sectors_error: string | null
  indices: number
  stocks: number
  unclassified: string[]
  cross_check: FoCrossCheck | null
  last_change: FoListChange | null
  underlyings: FoUnderlying[]
}
export type FoUniverseChange = {
  indices: number
  stocks: number
  added: string[]
  dropped: string[]
  unclassified: string[]
  problems: string[]
}
export type FoUniverseFileKind = 'lots' | 'sectors'
export const getFoUniverse = () => apiGet<FoUniverse>('/api/v1/market-data/fo-universe')
export const uploadFoUniverseFile = (kind: FoUniverseFileKind, content: string) =>
  apiPost<FoUniverseChange>(`/api/v1/settings/fo-universe/files/${encodeURIComponent(kind)}`, { content })
export const refreshFoUniverse = () => apiPost<FoUniverseChange>('/api/v1/settings/fo-universe/refresh', {})
// ---- The values set in the Settings pages (src/core/operator_settings.py) ----
export type OperatingValueKind = 'number' | 'integer' | 'choice'
export type OperatingValueValue = number | string | null
export type OperatingValue = {
  key: string
  /** The Settings page it is on (lib/settings-view.ts), and what it sits under there. */
  page: string
  heading: string
  /** Rarely changed: under Advanced at the end of its page. */
  advanced: boolean
  label: string
  help: string
  kind: OperatingValueKind
  unit: string | null
  minimum: number | null
  maximum: number | null
  choices: string[]
  /** What each choice is called; empty for a value that is on or off. */
  choice_labels: string[]
  nullable: boolean
  value: OperatingValueValue
  default: OperatingValueValue
  // True while a value saved in Settings replaces the default
  overridden: boolean
  updated_by: string | null
  updated_at: string | null
}
export const getOperatingValues = () => apiGet<{ values: OperatingValue[] }>('/api/v1/settings/operating-values')
export const setOperatingValue = (key: string, value: OperatingValueValue) =>
  apiPut<OperatingValue>(`/api/v1/settings/operating-values/${encodeURIComponent(key)}`, { value })
export const restoreOperatingValue = (key: string) =>
  apiDelete<OperatingValue>(`/api/v1/settings/operating-values/${encodeURIComponent(key)}`)
