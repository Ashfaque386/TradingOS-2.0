import { expect, test } from '@playwright/test'
import type { FitRow, FitWay } from '../lib/api'
import { fitRows, fitWords } from '../lib/fits'

// Which F&O names fit the money (lib/fits.ts). No browser, no backend.

const no: FitWay = { fits: false, words: 'One lot is too big', loss: null, tied_up: 162_500 }
const yes = (over: Partial<FitWay>): FitWay => ({ fits: true, words: 'It fits', loss: null, tied_up: null, ...over })
const row = (symbol: string, over: Partial<FitRow>) => ({ symbol, is_index: false, price: 100, lot: 50, share: yes({ tied_up: 100 }), future: no, up: no, down: no, ...over }) as FitRow
const ROWS = [row('DEARCO', {}), row('IDEA', { future: yes({ tied_up: 42_000 }) }), row('NIFTY', { up: yes({ loss: 1_826 }) }), row('UPCO', { down: yes({ loss: 900 }) })]

test('a name is listed by what fits it, and found by its letters', () => {
  const names = (filter: Parameters<typeof fitRows>[1], typed = '') => fitRows(ROWS, filter, typed).map((r) => r.symbol)
  expect(names('options')).toEqual(['NIFTY', 'UPCO']) // one way is enough
  expect(names('futures')).toEqual(['IDEA'])
  expect(names('none')).toEqual(['DEARCO'])
  expect(names('all', ' co')).toEqual(['DEARCO', 'UPCO'])
})

test('a cell says what one lot takes, or that it does not fit', () => {
  expect(fitWords(ROWS[2].up)).toBe('₹1,826') // what it can lose, for an option
  expect(fitWords(ROWS[1].future)).toBe('₹42,000') // what it is worth, for a future
  expect(fitWords(yes({ tied_up: 8_159 }))).toBe('₹8,159') // what it costs, for an index's option
  expect([fitWords(no), fitWords(yes({}))]).toEqual(['No', 'Fits'])
})
