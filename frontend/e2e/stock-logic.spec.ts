import { expect, test } from '@playwright/test'
import type { LiveOptionChainEntry } from '../lib/api'
import oldTabs from '../lib/old-tabs.json'
import { nearTheMoney } from '../lib/option-chain'
import { STOCK_TABS, companyName, findChoices, isSymbol, stockChoices, stockFromQuery, stockHref } from '../lib/stock-view'

// Markets > Stock: what its address asks for, finding a stock by name, and the strikes shown first. No
// browser, no backend.

test('the address says which stock and which of its parts; anything else is ignored, not obeyed', () => {
  expect(stockFromQuery('')).toEqual({ symbol: '', refused: '', tab: 'levels' })
  expect(stockFromQuery('?symbol=reliance&view=options')).toEqual({ symbol: 'RELIANCE', refused: '', tab: 'options' })
  expect(stockFromQuery('?symbol=M%26M&view=admin')).toEqual({ symbol: 'M&M', refused: '', tab: 'levels' })
  expect(stockFromQuery('?symbol=%3Cscript%3E')).toEqual({ symbol: '', refused: '<script>', tab: 'levels' })
})

test('a link to a stock holds only what it needs, and survives a round trip', () => {
  expect(stockHref('INFY')).toBe('/markets/stock?symbol=INFY')
  expect(stockHref('M&M', 'results')).toBe('/markets/stock?symbol=M%26M&view=results')
  expect(stockHref('')).toBe('/markets/stock')
  for (const tab of STOCK_TABS) {
    expect(stockFromQuery(stockHref('BAJAJ-AUTO', tab).split('?')[1])).toEqual({ symbol: 'BAJAJ-AUTO', refused: '', tab })
  }
})

test('a symbol is letters, digits and the few marks a listed name holds', () => {
  for (const ok of ['RELIANCE', 'M&M', 'BAJAJ-AUTO', 'NIFTY_50', 'A.B']) expect(isSymbol(ok), ok).toBe(true)
  for (const bad of ['', '  ', 'two words', 'a/b', 'x;y', 'A'.repeat(33)]) expect(isSymbol(bad), bad).toBe(false)
})

const LISTED = [
  { symbol: 'NIFTY', name: 'NIFTY 50', kind: 'index' as const, sector: null },
  { symbol: 'HDFCBANK', name: 'HDFC BANK LTD', kind: 'stock' as const, sector: 'Financial Services' },
  { symbol: 'M&M', name: 'MAHINDRA & MAHINDRA LTD', kind: 'stock' as const, sector: 'Automobile and Auto Components' },
  { symbol: 'KOTAKBANK', name: 'KOTAK MAHINDRA BANK LTD', kind: 'stock' as const, sector: null },
  { symbol: 'INFY', name: 'INFOSYS LIMITED', kind: 'stock' as const, sector: 'Information Technology' },
]

test('a stock is found by its symbol or by any word of its name, the likeliest first', () => {
  const choices = stockChoices(LISTED, ['INFY', 'E2EUPA'])
  expect(choices.map((c) => c.symbol)).toEqual(['NIFTY', 'HDFCBANK', 'M&M', 'KOTAKBANK', 'INFY', 'E2EUPA'])
  const found = (typed: string) => findChoices(choices, typed).map((c) => c.symbol)
  expect(found('infosys')).toEqual(['INFY'])
  expect(found('mahindra')).toEqual(['M&M', 'KOTAKBANK'])
  expect(found('bank')).toEqual(['HDFCBANK', 'KOTAKBANK'])
  expect(found('e2e')).toEqual(['E2EUPA'])
  expect(found('nifty')).toEqual(['NIFTY'])
  expect([found(''), found('zzz')]).toEqual([[], []])
  expect(findChoices(choices, 'a', 2)).toHaveLength(2)
})

test('a company is written as people write it, its initials left alone', () => {
  expect(['HDFC BANK LTD', 'INFOSYS LIMITED', 'MAHINDRA & MAHINDRA LTD', 'STATE BANK OF INDIA', 'ICICI BANK LTD.', 'Tata Motors'].map(companyName)).toEqual([
    'HDFC Bank Ltd', 'Infosys Limited', 'Mahindra & Mahindra Ltd', 'State Bank of India', 'ICICI Bank Ltd.', 'Tata Motors',
  ])
})

test('the strikes near the price come first, and all of them when the price is not known', () => {
  const entries = Array.from({ length: 40 }, (_, i) => ({ strike: 100 + i * 10 }) as LiveOptionChainEntry)
  expect(nearTheMoney(entries, 300).map((e) => e.strike)).toEqual(Array.from({ length: 21 }, (_, i) => 200 + i * 10))
  expect(nearTheMoney(entries, 110, 2).map((e) => e.strike)).toEqual([100, 110, 120, 130])
  expect([nearTheMoney(entries, null).length, nearTheMoney(entries, 105).length]).toEqual([40, 40])
})

test('each view that left the old Analysis page leads to the page that has it now', () => {
  const left = oldTabs.filter((entry) => entry.key === 'tab')
  for (const from of ['/analysis', '/markets/analysis']) {
    const views = left.filter((entry) => entry.from === from)
    expect(views.map((entry) => entry.value).sort()).toEqual(['chain', 'fundamentals', 'providers', 'pulse', 'technical'])
    for (const { value, to } of views) {
      if (value === 'pulse') expect(to).toBe('/markets/overview')
      else if (value === 'providers') expect(to).toBe('/system')
      else expect(stockFromQuery(to.split('?')[1]).tab, value).not.toBe('levels')
    }
  }
})
