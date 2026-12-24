import { expect, test } from '@playwright/test'
import type { FoUnderlying, FoUniverse } from '../lib/api'
import { changeSummary, crossCheckSummary, filterUnderlyings, listSummary, lotText, sectorSummary, sectorText } from '../lib/fo-universe'

// Settings > F&O universe: the words for what the server returned. No browser, no backend.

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
  underlyings: [],
  ...over,
})

test('the list says how many, from where and when, in India time', () => {
  expect(listSummary(universe({}))).toBe('6 indices and 218 stocks, from NSE fo_mktlots.csv, as of 07 Dec 2026, 08:20:04 IST.')
  expect(listSummary(universe({ indices: 1, stocks: 1 }))).toContain('1 index and 1 stock,')
  expect(listSummary(universe({ loaded: false }))).toBeNull()
})

test('sectors name the stocks left unclassified instead of guessing them', () => {
  expect(sectorSummary(universe({}))).toContain('Every stock has one.')
  expect(sectorSummary(universe({ unclassified: ['TMPV', 'XYZ'] }))).toContain('2 unclassified (not in that file, so not guessed): TMPV, XYZ.')
  expect(sectorSummary(universe({ sectors_source: null }))).toBe('No sectors loaded yet: every stock is unclassified.')
})

test('the cross-check says it did not run, agreed, or what each side lacks', () => {
  expect(crossCheckSummary(null).text).toContain('Not cross-checked')
  expect(crossCheckSummary({ source: 'Upstox instrument master', agrees: true, missing_there: [], only_there: [] })).toEqual({
    ok: true,
    text: 'Matches the Upstox instrument master.',
  })
  const disagreement = crossCheckSummary({ source: 'Upstox instrument master', agrees: false, missing_there: ['TMPV'], only_there: ['ZOMATO'] })
  expect(disagreement.ok).toBe(false)
  expect(disagreement.text).toBe(
    'Disagrees: the Upstox instrument master has no futures for TMPV; NSE’s list does not have ZOMATO. The Screener follows NSE’s list.',
  )
})

test('a change lists what was added and dropped, and any problem', () => {
  expect(changeSummary({ indices: 6, stocks: 7, added: [], dropped: ['INFY'], unclassified: ['TMPV'], problems: [] })).toBe(
    '6 indices and 7 stocks listed; no longer listed: INFY; 1 unclassified.',
  )
  expect(changeSummary({ indices: 0, stocks: 0, added: [], dropped: [], unclassified: [], problems: ['answered 403'] })).toContain(
    'Problems: answered 403.',
  )
})

test('cells: an index has no sector, a stock without one is unclassified, a lot names its month', () => {
  expect(sectorText(row({ kind: 'index', sector: null }))).toBe('Index')
  expect(sectorText(row({ sector: null }))).toBe('Unclassified')
  expect(lotText(row({}))).toBe('650 (DEC-26)')
  expect(lotText(row({ lot_size: 31100, lot_month: null }))).toBe('31,100')
  expect(lotText(row({ lot_size: null }))).toBe('—')
})

test('the search matches symbol, name or sector, unclassified included', () => {
  const rows = [
    row({}),
    row({ symbol: 'TMPV', name: 'TATA MOTORS PASS VEH LTD', sector: null }),
    row({ symbol: 'INFY', name: 'INFOSYS LIMITED', sector: 'Information Technology' }),
    row({ symbol: 'NIFTY', name: 'NIFTY 50', kind: 'index', sector: null, sector_source: null }),
  ]
  expect(filterUnderlyings(rows, '').length).toBe(4)
  // an index has no sector but is not "unclassified": it is found as an index
  expect(filterUnderlyings(rows, 'index').map((r) => r.symbol)).toEqual(['NIFTY'])
  expect(filterUnderlyings(rows, 'financial').map((r) => r.symbol)).toEqual(['HDFCBANK'])
  expect(filterUnderlyings(rows, 'UNCLASS').map((r) => r.symbol)).toEqual(['TMPV'])
  expect(filterUnderlyings(rows, 'infosys').map((r) => r.symbol)).toEqual(['INFY'])
})
