import { expect, test } from '@playwright/test'
import type { FoUnderlying, FoUniverse } from '../lib/api'
import { changeSummary, crossCheckSummary, filterUnderlyings, howMany, lastChangeWords, listSummary, lotText, sectorSummary, sectorText } from '../lib/fo-universe'

// Settings > F&O stocks: the words for what the server returned. No browser, no backend.

const row = (over: Partial<FoUnderlying>): FoUnderlying => ({
  symbol: 'HDFCBANK',
  kind: 'stock',
  name: 'HDFC BANK LTD',
  lot_size: 650,
  lot_month: 'DEC-26',
  sector: 'Financial Services',
  sector_source: 'NSE Indices Nifty Total Market (Industry)',
  sector_as_of: '2026-12-07',
  first_seen: '2026-12-07',
  last_seen: '2026-12-07',
  ...over,
})

const universe = (over: Partial<FoUniverse>): FoUniverse => ({
  loaded: true,
  notice: null,
  fetch: 'on',
  list_source: 'NSE fo_mktlots.csv',
  list_as_of: '2026-12-07T08:20:04+05:30',
  list_error: null,
  sectors_source: 'NSE Indices Nifty Total Market (Industry)',
  sectors_as_of: '2026-12-07T08:20:05+05:30',
  sectors_error: null,
  indices: 6,
  stocks: 218,
  unclassified: [],
  cross_check: null,
  last_change: null,
  underlyings: [],
  ...over,
})

test('the list says how many, who keeps it and when it was read, in India time', () => {
  expect(howMany(universe({}))).toBe('218 stocks and 6 indices')
  expect(howMany({ stocks: 1, indices: 1 })).toBe('1 stock and 1 index')
  expect(listSummary(universe({}))).toBe('The Data ingestion agent reads NSE’s list every morning at 8:20 AM. This one is from 7 Dec 2026, 8:20 AM.')
  expect(listSummary(universe({ fetch: 'off' }))).toContain('The daily check is switched off below')
  expect(listSummary(universe({ loaded: false }))).toBeNull()
})

test('only stocks without a sector are named, and a long list is cut short', () => {
  expect(sectorSummary(universe({}))).toBeNull()
  expect(sectorSummary(universe({ unclassified: ['TMPV'] }))).toBe('1 stock has no sector, because NSE’s sector list does not name it: TMPV.')
  expect(sectorSummary(universe({ unclassified: ['TMPV', 'XYZ'] }))).toBe('2 stocks have no sector, because NSE’s sector list does not name them: TMPV, XYZ.')
  expect(sectorSummary(universe({ unclassified: Array.from({ length: 10 }, (_, i) => `S${i}`) }))).toContain('S7 and 2 more.')
  expect(sectorSummary(universe({ sectors_source: null }))).toBe('No sectors have been read yet, so no stock has one.')
})

test('the comparison with the broker says it did not run, agreed, or what each side lacks', () => {
  expect(crossCheckSummary(null)).toEqual({ ok: true, text: 'It is compared with Upstox’s list when Upstox is connected.' })
  expect(crossCheckSummary({ source: 'Upstox instrument master', agrees: true, missing_there: [], only_there: [] })).toEqual({ ok: true, text: 'It matches Upstox.' })
  expect(crossCheckSummary({ source: 'Upstox instrument master', agrees: false, missing_there: ['TMPV'], only_there: ['ZOMATO'] })).toEqual({
    ok: false,
    text: 'It does not match Upstox: Upstox has no futures for TMPV; NSE does not list ZOMATO. The app follows NSE.',
  })
})

test('a refresh lists what was added and dropped, and any problem', () => {
  expect(changeSummary({ indices: 6, stocks: 7, added: [], dropped: ['INFY'], unclassified: ['TMPV'], problems: [] })).toBe('7 stocks and 6 indices; no longer listed: INFY.')
  expect(changeSummary({ indices: 6, stocks: 7, added: [], dropped: [], unclassified: [], problems: [] })).toBe('7 stocks and 6 indices; nothing was added or dropped.')
  expect(changeSummary({ indices: 0, stocks: 0, added: [], dropped: [], unclassified: [], problems: ['answered 403'] })).toContain('Not everything could be read: answered 403.')
})

test('the last change names the stocks and the lot sizes that changed', () => {
  const lots = [{ symbol: 'TCS', before: 175, after: 225 }]
  expect(lastChangeWords({ at: '2026-12-24T02:50:00Z', added: ['ABC'], dropped: ['XYZ'], lots })).toBe('added ABC; no longer listed: XYZ; new lot size for TCS (175 to 225)')
  const more = Array.from({ length: 6 }, (_, i) => ({ symbol: `S${i}`, before: 1, after: 2 }))
  expect(lastChangeWords({ at: '2026-12-24T02:50:00Z', added: [], dropped: [], lots: more })).toBe('new lot sizes for S0, S1, S2, S3, S4, S5')
})

test('cells: an index has no sector, a stock without one says so', () => {
  expect(sectorText(row({ kind: 'index', sector: null }))).toBe('Index')
  expect(sectorText(row({ sector: null }))).toBe('No sector')
  expect(lotText(row({}))).toBe('650')
  expect(lotText(row({ lot_size: 31100 }))).toBe('31,100')
  expect(lotText(row({ lot_size: null }))).toBe('—')
})

test('the search matches symbol, name or sector', () => {
  const rows = [
    row({}),
    row({ symbol: 'TMPV', name: 'TATA MOTORS PASS VEH LTD', sector: null }),
    row({ symbol: 'INFY', name: 'INFOSYS LIMITED', sector: 'Information Technology' }),
    row({ symbol: 'NIFTY', name: 'NIFTY 50', kind: 'index', sector: null, sector_source: null }),
  ]
  expect(filterUnderlyings(rows, '').length).toBe(4)
  // an index has no sector, but it is found as an index
  expect(filterUnderlyings(rows, 'index').map((r) => r.symbol)).toEqual(['NIFTY'])
  expect(filterUnderlyings(rows, 'financial').map((r) => r.symbol)).toEqual(['HDFCBANK'])
  expect(filterUnderlyings(rows, 'NO SECTOR').map((r) => r.symbol)).toEqual(['TMPV'])
  expect(filterUnderlyings(rows, 'infosys').map((r) => r.symbol)).toEqual(['INFY'])
})
