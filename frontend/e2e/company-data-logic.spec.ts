import { expect, test } from '@playwright/test'
import { crore, fetchSummary, indicatorLine, macroDraftProblem, quarterName, revenueLabel, rupees } from '../lib/company-data'

// Gap G28: how company results, valuation and macro figures read in the console.

test.describe('company results and macro figures, in words', () => {
  test('rupees as filed read in crore, and a missing figure says it was not filed', () => {
    expect([crore('492440000000.00'), crore('423400000.00')]).toEqual(['₹49,244 cr', '₹42.34 cr'])
    expect(crore(null)).toBe('Not filed')
    expect(crore('not a number')).toBe('Not filed')
    expect(rupees('1485.6')).toBe('₹1,485.60')
    expect(rupees(null)).toBe('—')
  })

  test('a quarter is named by its months, and a bank’s revenue line is called what it is', () => {
    expect(quarterName('2026-07-01', '2026-09-30')).toBe('Jul–Sep 2026')
    expect(quarterName('2025-10-01', '2025-12-31')).toBe('Oct–Dec 2025')
    expect(revenueLabel({ revenue_basis: 'revenue_from_operations' })).toBe('Revenue from operations')
    expect(revenueLabel({ revenue_basis: 'total_income' })).toContain('Total income')
  })

  test('the last fetch is described as it went', () => {
    const base = { pipeline: 'fundamentals', completed_at: '2026-12-05T02:15:00+00:00', failed: [], error: null }
    expect(fetchSummary({ ...base, status: null, completed_at: null }, 'Company results')).toBe('Company results: not fetched yet.')
    expect(fetchSummary({ ...base, status: 'success' }, 'Company results')).toBe('Company results: last fetched 5 Dec 2026, 7:45 AM.')
    expect(fetchSummary({ ...base, status: 'partial', failed: ['TCS'] }, 'Company results')).toBe(
      'Company results: last fetched 5 Dec 2026, 7:45 AM; some sources refused (TCS).',
    )
    expect(fetchSummary({ ...base, status: 'failed', failed: ['cpi', 'iip'] }, 'Macro data')).toBe(
      'Macro data: the last fetch failed, 5 Dec 2026, 7:45 AM (cpi, iip).',
    )
  })

  test('an old figure says it is the newest published and old', () => {
    const cpi = { indicator: 'cpi_inflation' as const, month: '2025-12', value_pct: '1.33', base_year: '2012', stale: true }
    expect(indicatorLine(cpi)).toBe('CPI inflation: 1.33% year on year, December 2025 (base 2012). The newest MOSPI has published, and it is old')
    expect(indicatorLine({ ...cpi, indicator: 'iip_growth', month: '2026-10', value_pct: '13.2', base_year: '2022-23', stale: false })).toBe(
      'IIP growth: 13.20% year on year, October 2026 (base 2022-23)',
    )
  })

  test('a macro date needs a day and a few words', () => {
    expect(macroDraftProblem('', 'MPC decision')).toBe('Pick a date.')
    expect(macroDraftProblem('2027-02-06', 'no')).toContain('at least 3')
    expect(macroDraftProblem('2027-02-06', 'x'.repeat(161))).toContain('160')
    expect(macroDraftProblem('2027-02-06', 'MPC decision')).toBeNull()
  })
})
