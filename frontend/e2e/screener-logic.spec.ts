import { expect, test } from '@playwright/test'
import { composite, contrastRatio, parseColor } from '../lib/contrast'
import type { Role } from '../lib/api'
import { NAV_TARGETS, navFor } from '../lib/nav'
import { SCREENER_VIEWS, screenerViewFor } from '../lib/screener-view'

// The contrast arithmetic (e2e/colours-logic.spec.ts measures the themes with it) and the list of the
// Screener's pages. No browser, no backend.

test.describe('contrast arithmetic', () => {
  test('black on white is 21:1 and a colour against itself is 1:1', () => {
    const white = parseColor('#fff')!
    const black = parseColor('#000000')!
    expect(contrastRatio(black, white)).toBeCloseTo(21, 5)
    expect(contrastRatio(white, white)).toBeCloseTo(1, 5)
  })

  test('agrees with a published pair (#767676 on white is the 4.54:1 AA threshold example)', () => {
    expect(contrastRatio(parseColor('#767676')!, parseColor('#ffffff')!)).toBeCloseTo(4.54, 2)
  })

  test('reads rgba() and composites a translucent colour over its background', () => {
    const half = parseColor('rgba(255, 255, 255, 0.5)')!
    expect(half.a).toBe(0.5)
    const mixed = composite(half, { r: 0, g: 0, b: 0 })
    expect(mixed.r).toBeCloseTo(127.5, 5)
  })

  test('refuses what it cannot measure rather than guessing', () => {
    expect(parseColor('var(--up)')).toBeNull()
    expect(parseColor('rebeccapurple')).toBeNull()
    expect(parseColor('rgb(300, 0, 0)')).toBeNull()
  })
})

test.describe('the pages that show the Screener\'s figures', () => {
  test('have one entry each, and each is in the menu', () => {
    const hrefs = SCREENER_VIEWS.map((view) => view.href)
    expect(new Set(hrefs).size).toBe(hrefs.length)
    expect(new Set(SCREENER_VIEWS.map((view) => view.id)).size).toBe(SCREENER_VIEWS.length)
    for (const view of SCREENER_VIEWS) {
      expect(NAV_TARGETS.find((page) => page.href === view.href)?.label, view.href).toBe(view.label)
    }
  })

  test('a path is matched to its own page', () => {
    expect(screenerViewFor('/markets')?.id).toBe('board')
    expect(screenerViewFor('/markets/')?.id).toBe('board')
    expect(screenerViewFor('/markets/stock')?.id).toBe('stock')
    expect(screenerViewFor('/markets/stock/RELIANCE')?.id).toBe('stock')
    expect(screenerViewFor('/markets/overview')?.id).toBe('overview')
    expect(screenerViewFor('/markets/method')?.id).toBe('method')
    expect(screenerViewFor('/trades/mine')?.id).toBe('journal')
  })

  test('any other path, or one that only starts with the same letters, is not one of them', () => {
    expect(screenerViewFor('/')).toBeNull()
    expect(screenerViewFor('/trades')).toBeNull()
    expect(screenerViewFor('/marketsquare')).toBeNull()
  })

  test('are offered to every role (they only read)', () => {
    const roles: Role[] = ['SystemAdministrator', 'PortfolioManager', 'RiskManager', 'ReadOnlyAuditor']
    for (const role of roles) expect(navFor(role).some((page) => page.href === '/markets'), role).toBe(true)
  })
})
