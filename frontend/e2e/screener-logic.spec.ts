import { readFileSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import { AA_GRAPHICS, AA_TEXT, composite, contrastRatio, parseColor } from '../lib/contrast'
import type { Role } from '../lib/api'
import { navFor } from '../lib/search-index'
import { SCREENER_VIEWS, screenerViewFor } from '../lib/screener-view'

// The Screener's pure parts: its colour tokens measured against WCAG AA in every palette that sets
// its own background, and its views. No browser, no backend.

const CSS = readFileSync(path.resolve(__dirname, '../styles/globals.css'), 'utf8')

/** The custom properties set directly inside the first block whose selector is `selector`. */
function block(selector: string): Record<string, string> {
  const start = CSS.indexOf(`${selector} {`)
  if (start < 0) throw new Error(`no ${selector} block in globals.css`)
  const open = CSS.indexOf('{', start)
  let depth = 0
  let end = open
  for (; end < CSS.length; end++) {
    if (CSS[end] === '{') depth++
    if (CSS[end] === '}' && --depth === 0) break
  }
  const body = CSS.slice(open + 1, end).replace(/\/\*[\s\S]*?\*\//g, '')
  const vars: Record<string, string> = {}
  for (const match of body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) vars[match[1]] = match[2].trim()
  return vars
}

const ROOT = block(':root')
// Every palette that paints its own background must say what the screener colours are on it.
const PALETTES = ['nominal', 'caution', 'risk', 'neutral', 'light', 'contrast'].map((name) => ({
  name,
  vars: { ...ROOT, ...block(`[data-palette='${name}']`) },
  ownBackground: '--background' in block(`[data-palette='${name}']`),
}))

const TEXT_TOKENS = ['--bull', '--bear', '--liquidity', '--level-support', '--level-resistance', '--chop']
const FILL_TOKENS = ['--zone-demand', '--zone-supply']
const SCREENER_TOKENS = [...TEXT_TOKENS, ...FILL_TOKENS]

function color(vars: Record<string, string>, token: string) {
  const parsed = parseColor(vars[token] ?? '')
  if (!parsed) throw new Error(`${token} is not a literal colour: ${vars[token]}`)
  return parsed
}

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
    expect(parseColor('var(--bull)')).toBeNull()
    expect(parseColor('rebeccapurple')).toBeNull()
    expect(parseColor('rgb(300, 0, 0)')).toBeNull()
  })
})

test.describe('screener colour tokens', () => {
  test('are defined in the base palette', () => {
    for (const token of SCREENER_TOKENS) expect(ROOT[token], token).toBeTruthy()
  })

  test('are redefined by every palette that paints its own background', () => {
    for (const palette of PALETTES.filter((p) => p.ownBackground)) {
      const own = block(`[data-palette='${palette.name}']`)
      for (const token of SCREENER_TOKENS) expect(own[token], `${palette.name} ${token}`).toBeTruthy()
    }
  })

  for (const palette of [{ name: 'base', vars: ROOT }, ...PALETTES]) {
    test(`read as text (AA 4.5:1) on the background and on cards, in the ${palette.name} palette`, () => {
      const surfaces = [color(palette.vars, '--background'), color(palette.vars, '--card')]
      for (const token of TEXT_TOKENS) {
        for (const surface of surfaces) {
          const ratio = contrastRatio(color(palette.vars, token), surface)
          expect(ratio, `${token} in ${palette.name}: ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(AA_TEXT)
        }
      }
    })

    test(`zone fills keep text over them readable and stay faint, in the ${palette.name} palette`, () => {
      const background = color(palette.vars, '--background')
      const foreground = color(palette.vars, '--foreground')
      for (const token of FILL_TOKENS) {
        const fill = color(palette.vars, token)
        expect(fill.a, `${token} must be translucent`).toBeLessThanOrEqual(0.2)
        const under = composite(fill, background)
        expect(contrastRatio(foreground, under), `text over ${token}`).toBeGreaterThanOrEqual(AA_TEXT)
        // A zone's edge is drawn in --bull/--bear: it must stand out from its own fill.
        const edge = color(palette.vars, token === '--zone-demand' ? '--bull' : '--bear')
        expect(contrastRatio(edge, under), `edge of ${token}`).toBeGreaterThanOrEqual(AA_GRAPHICS)
      }
    })
  }
})

test.describe('screener views', () => {
  test('have one entry each, all under /screener', () => {
    const hrefs = SCREENER_VIEWS.map((view) => view.href)
    expect(new Set(hrefs).size).toBe(hrefs.length)
    expect(new Set(SCREENER_VIEWS.map((view) => view.id)).size).toBe(SCREENER_VIEWS.length)
    for (const href of hrefs) expect(href === '/screener' || href.startsWith('/screener/')).toBe(true)
  })

  test('a path is matched to its own view, the root to the board', () => {
    expect(screenerViewFor('/screener')?.id).toBe('board')
    expect(screenerViewFor('/screener/')?.id).toBe('board')
    expect(screenerViewFor('/screener/chart')?.id).toBe('chart')
    expect(screenerViewFor('/screener/chart/RELIANCE')?.id).toBe('chart')
    expect(screenerViewFor('/screener/overview')?.id).toBe('overview')
    expect(screenerViewFor('/screener/method')?.id).toBe('method')
  })

  test('a path outside the section, or one that only starts with its name, is not a screener view', () => {
    expect(screenerViewFor('/')).toBeNull()
    expect(screenerViewFor('/analysis')).toBeNull()
    expect(screenerViewFor('/screeners')).toBeNull()
  })

  test('is offered to every role (it only reads)', () => {
    const roles: Role[] = ['SystemAdministrator', 'PortfolioManager', 'RiskManager', 'ReadOnlyAuditor']
    for (const role of roles) expect(navFor(role).some((page) => page.href === '/screener'), role).toBe(true)
  })
})
