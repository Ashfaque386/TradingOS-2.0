// The data lake's status said in words: a pipeline's name, its light, and how far behind the newest
// daily data is. The figures come from `GET /market-data/datalake/status`.

const PIPELINES: Record<string, string> = {
  incremental_daily: 'Daily prices',
  intraday_minute: 'Minute prices',
  corporate_actions: 'Splits and dividends',
  instrument_master: 'List of instruments',
  bhavcopy_fallback: 'NSE’s own daily file, when the broker fails',
  catalog_refresh: 'Index of the price files',
  data_lake_backup: 'Backup of the price files',
  history_backfill: 'Older history',
  history_gap_repair: 'Missing days filled in',
  fo_universe: 'F&O stock list',
  macro_data: 'Economic figures',
  macro_dates: 'Coming economic dates',
  nse_calendar: 'NSE’s holiday list',
}

/** What a download fetches, in words; one this list does not know keeps its own name, spaced out. */
export function pipelineLabel(pipeline: string): string {
  const spaced = pipeline.replaceAll('_', ' ').trim()
  return PIPELINES[pipeline] ?? spaced.charAt(0).toUpperCase() + spaced.slice(1)
}

const SOURCES: Record<string, string> = { broker_market_data: 'Broker', local_filesystem: 'This computer', duckdb_catalog: 'This computer', 'mospi+rbi': 'MOSPI and RBI', 'rbi+mospi': 'RBI and MOSPI', 'NSE fo_mktlots.csv': 'NSE' }

/** Where a run's data came from, in words. */
export const sourceLabel = (source: string) => SOURCES[source] ?? source

/** What went wrong, without the name the code gives the error. */
export const plainError = (error: string) => error.replace(/^\w+(Error|Exception): (?=.)/, '')

export type Light = 'green' | 'amber' | 'red' | 'gray'

/** A pipeline's last run as a light: green succeeded, amber partial, red failed, gray never ran. */
export function statusLight(status: string | null): Light {
  if (status === 'success') return 'green'
  if (status === 'failed') return 'red'
  if (status === 'partial') return 'amber'
  return 'gray'
}

/** How far the newest daily data is from the day a backtest requires, and whether that is a problem. */
export function behindWords(behind: number | null): { text: string; tone: 'ok' | 'bad' | 'none' } {
  if (behind === null) return { text: 'no daily data in the lake', tone: 'none' }
  if (behind === 0) return { text: 'current', tone: 'ok' }
  return { text: `${behind} trading day${behind === 1 ? '' : 's'} behind`, tone: 'bad' }
}
