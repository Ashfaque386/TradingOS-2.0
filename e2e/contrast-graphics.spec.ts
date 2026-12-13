import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, api, login, parseSeedOutput, runSeedScript, tokenFor } from './utils'

// WCAG 2.1 AA non-text contrast (1.4.11) and visible focus (2.4.7) on what the pages draw, in both
// modes. e2e/contrast.spec.ts measures text; this measures, at 3:1 against what is painted behind:
//
// - chart marks: the stroke or solid fill of each shape in a chart (an SVG marked role="img", or a
//   Recharts surface). Gridlines, axes, ticks and reference lines are decoration and left out, and so
//   are translucent fills (an area or zone under 50% opacity): the line or outline carries the data;
// - form controls: what shows where a control is (text fields, selects, text areas, check boxes and
//   radios), the stronger of its border and its own fill against what surrounds it;
// - focus: the first tab stops of each page (12 at most) must show an outline or a ring, and it must
//   reach 3:1 against what surrounds the control.
//
// A fresh test database draws few charts, so a second test per mode seeds data and visits each chart
// the console has (Market Analysis with every overlay, the Screener's order-block chart, a backtest's
// equity and Monte Carlo panels, the paper desk's payoff, Mission Control's trend), and requires each
// to have drawn something before judging it.
//
// Disabled controls are exempt, as WCAG allows. Colours are read through a canvas, so oklch() and
// named colours come back as sRGB; backgrounds are composited from the page up, gradients by their
// lightest and darkest stop over what is below them.

const PAGES = [
  '/',
  '/mission-control',
  '/strategies',
  '/backtests',
  '/orders',
  '/portfolio',
  '/paper-trading',
  '/agent-fleet',
  '/analysis',
  '/audit',
  '/chat',
  '/investor-reports',
  '/settings',
  '/settings?section=users',
  '/settings?section=security',
  '/screener',
  '/screener/chart',
  '/screener/overview',
  '/screener/journal',
  '/screener/method',
]
const TAB_STOPS = 12

type Miss = { page: string; kind: string; ratio: number; fg: string; bg: string; where: string }

/** The probe, defined in the page once: colour maths and what is behind an element. */
async function installProbe(page: Page) {
  await page.evaluate(() => {
    type Rgb = { r: number; g: number; b: number }
    const canvas = document.createElement('canvas')
    canvas.width = canvas.height = 1
    const ctx = canvas.getContext('2d', { willReadFrequently: true })!
    const rgba = (css: string) => {
      ctx.clearRect(0, 0, 1, 1)
      ctx.fillStyle = '#000'
      ctx.fillStyle = css
      ctx.fillRect(0, 0, 1, 1)
      const d = ctx.getImageData(0, 0, 1, 1).data
      return { r: d[0], g: d[1], b: d[2], a: d[3] / 255 }
    }
    const channel = (v: number) => {
      const c = v / 255
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    }
    const lum = (c: Rgb) => 0.2126 * channel(c.r) + 0.7152 * channel(c.g) + 0.0722 * channel(c.b)
    const ratio = (a: Rgb, b: Rgb) => {
      const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x)
      return (hi + 0.05) / (lo + 0.05)
    }
    const over = (t: Rgb & { a: number }, b: Rgb): Rgb => ({
      r: t.r * t.a + b.r * (1 - t.a),
      g: t.g * t.a + b.g * (1 - t.a),
      b: t.b * t.a + b.b * (1 - t.a),
    })
    const hex = (c: Rgb) => '#' + [c.r, c.g, c.b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('')
    const STOP = /(?:rgba?|hsla?|oklch|oklab|lab|lch|color)\([^()]*\)|#[0-9a-f]{3,8}\b|\btransparent\b/gi
    const stops = (image: string) => (image.match(STOP) ?? []).map(rgba)
    const extremes = (colours: Rgb[]): Rgb[] => {
      if (colours.length <= 2) return colours
      const sorted = [...colours].sort((a, b) => lum(a) - lum(b))
      return [sorted[0], sorted[sorted.length - 1]]
    }
    /** What is painted behind `el` (its ancestors, not itself): the lightest and darkest candidates. */
    const behind = (el: Element | null): Rgb[] => {
      const chain: Element[] = []
      for (let e = el; e; e = e.parentElement) {
        chain.push(e)
        const s = getComputedStyle(e)
        if (rgba(s.backgroundColor).a >= 1) break
      }
      let out: Rgb[] = [{ r: 255, g: 255, b: 255 }]
      for (const e of chain.reverse()) {
        const s = getComputedStyle(e)
        const c = rgba(s.backgroundColor)
        if (c.a > 0) out = out.map((b) => over(c, b))
        if (s.backgroundImage !== 'none' && !/url\(/.test(s.backgroundImage)) {
          const layer = stops(s.backgroundImage)
          if (layer.length > 0) out = extremes(out.flatMap((b) => layer.map((t) => over(t, b))))
        }
      }
      return out
    }
    const where = (el: Element) => {
      const parts: string[] = []
      for (let e: Element | null = el; e && parts.length < 3; e = e.parentElement) {
        const cls = (e.getAttribute('class') ?? '').split(/\s+/).filter(Boolean).slice(0, 3).join('.')
        parts.unshift(e.tagName.toLowerCase() + (cls ? `.${cls}` : ''))
      }
      return parts.join(' > ')
    }
    /** The worst contrast of `colour` (with its own alpha) against the backgrounds. */
    const worst = (colour: Rgb & { a: number }, bgs: Rgb[]) => {
      let w = { r: Infinity, fg: bgs[0], bg: bgs[0] }
      for (const b of bgs) {
        const fg = over(colour, b)
        const r = ratio(fg, b)
        if (r < w.r) w = { r, fg, bg: b }
      }
      return w
    }
    ;(window as unknown as { __probe: unknown }).__probe = { rgba, ratio, over, hex, behind, where, worst }
  })
}

type Probe = {
  rgba: (css: string) => { r: number; g: number; b: number; a: number }
  hex: (c: { r: number; g: number; b: number }) => string
  behind: (el: Element | null) => { r: number; g: number; b: number }[]
  where: (el: Element) => string
  worst: (
    colour: { r: number; g: number; b: number; a: number },
    bgs: { r: number; g: number; b: number }[],
  ) => { r: number; fg: { r: number; g: number; b: number }; bg: { r: number; g: number; b: number } }
}

async function graphicsAndControls(page: Page, path: string): Promise<{ checked: number; found: Miss[] }> {
  return page.evaluate((pagePath) => {
    const p = (window as unknown as { __probe: Probe }).__probe
    const found: Miss[] = []
    let checked = 0
    const DECOR = /grid|axis|tick|reference|cartesian-axis|guide|zone|background|cursor|tooltip|legend/i
    const charts = Array.from(document.querySelectorAll('svg[role="img"], svg.recharts-surface, svg.screener-svg'))
    for (const svg of charts) {
      const bgs = p.behind(svg.parentElement)
      for (const shape of Array.from(svg.querySelectorAll('path, line, polyline, polygon, rect, circle, ellipse'))) {
        let decorative = false
        for (let e: Element | null = shape; e && e !== svg; e = e.parentElement) {
          if (DECOR.test(e.getAttribute('class') ?? '')) decorative = true
        }
        if (decorative || shape.closest('defs, clipPath, mask, marker')) continue
        const box = (shape as SVGGraphicsElement).getBoundingClientRect()
        if (box.width < 2 && box.height < 2) continue
        const s = getComputedStyle(shape)
        if (s.visibility !== 'visible' || s.display === 'none') continue
        const opacity = Number(s.opacity)
        const candidates: { kind: string; colour: { r: number; g: number; b: number; a: number } }[] = []
        if (s.stroke !== 'none' && parseFloat(s.strokeWidth) >= 1) {
          const c = p.rgba(s.stroke)
          const a = c.a * Number(s.strokeOpacity) * opacity
          if (a >= 0.5) candidates.push({ kind: 'chart line', colour: { ...c, a } })
        }
        if (s.fill !== 'none' && !s.fill.startsWith('url(')) {
          const c = p.rgba(s.fill)
          const a = c.a * Number(s.fillOpacity) * opacity
          if (a >= 0.5 && box.width >= 2 && box.height >= 2) candidates.push({ kind: 'chart mark', colour: { ...c, a } })
        }
        if (candidates.length === 0) continue
        checked++
        // A mark passes if either its outline or its fill stands out (a candle with a dark fill and a
        // bright edge is visible by its edge).
        const best = candidates.map((c) => ({ ...c, w: p.worst(c.colour, bgs) })).sort((a, b) => b.w.r - a.w.r)[0]
        if (best.w.r < 3) {
          found.push({ page: pagePath, kind: best.kind, ratio: Math.round(best.w.r * 100) / 100, fg: p.hex(best.w.fg), bg: p.hex(best.w.bg), where: p.where(shape) })
        }
      }
    }
    const controls = Array.from(
      document.querySelectorAll<HTMLElement>(
        'input:not([type=hidden]):not([type=range]):not([type=submit]):not([type=button]), select, textarea',
      ),
    )
    for (const control of controls) {
      if (control.matches(':disabled') || control.closest('[aria-disabled="true"], [inert]')) continue
      const box = control.getBoundingClientRect()
      if (box.width < 2 || box.height < 2) continue
      const s = getComputedStyle(control)
      if (s.visibility !== 'visible' || s.display === 'none' || Number(s.opacity) < 0.1) continue
      // A check box or radio drawn by its label (the input itself hidden) is measured where it is drawn.
      const bgs = p.behind(control.parentElement)
      const options: { r: number; fg: { r: number; g: number; b: number }; bg: { r: number; g: number; b: number } }[] = []
      for (const side of ['Top', 'Right', 'Bottom', 'Left'] as const) {
        if (s.getPropertyValue(`border-${side.toLowerCase()}-style`) !== 'none' && parseFloat(s.getPropertyValue(`border-${side.toLowerCase()}-width`)) > 0) {
          options.push(p.worst(p.rgba(s.getPropertyValue(`border-${side.toLowerCase()}-color`)), bgs))
          break
        }
      }
      const fill = p.rgba(s.backgroundColor)
      if (fill.a > 0) options.push(p.worst(fill, bgs))
      if (['checkbox', 'radio'].includes((control as HTMLInputElement).type) && s.appearance !== 'none') continue // drawn by the browser
      // A borderless field inside a box its wrapper draws (a search box with an icon) is identified by
      // the wrapper's border: measured there, against what is behind the wrapper.
      let measured: Element = control
      if (options.length === 0) {
        for (let e = control.parentElement, depth = 0; e && depth < 2; e = e.parentElement, depth++) {
          const ws = getComputedStyle(e)
          if (ws.borderTopStyle !== 'none' && parseFloat(ws.borderTopWidth) > 0) {
            options.push(p.worst(p.rgba(ws.borderTopColor), p.behind(e.parentElement)))
            measured = e
            break
          }
        }
      }
      checked++
      const best = options.sort((a, b) => b.r - a.r)[0]
      if (!best || best.r < 3) {
        found.push({ page: pagePath, kind: best ? 'control boundary' : 'control with no boundary', ratio: best ? Math.round(best.r * 100) / 100 : 1, fg: best ? p.hex(best.fg) : '-', bg: best ? p.hex(best.bg) : '-', where: p.where(measured) })
      }
    }
    return { checked, found }
  }, path)
}

/** The chart marks measured on the page (and how many), without the controls. */
async function chartMarks(page: Page, label: string): Promise<{ checked: number; found: Miss[] }> {
  const result = await graphicsAndControls(page, label)
  return { checked: result.checked, found: result.found.filter((m) => m.kind.startsWith('chart')) }
}

type Seeded = { analysisSymbol: string; paperUnderlying: string; backtestRunId: string }

/** Data for every chart, made once: the same seeds the feature specs use, and a backtest with a
 * Monte Carlo result made through the API (as e2e/backtests.spec.ts does). */
async function seedCharts(): Promise<Seeded> {
  const bars = parseSeedOutput(runSeedScript('seed_e2e_recent_bars.py'))
  runSeedScript('seed_e2e_screener.py', [], { TRADINGOS_E2E_SEED: '1' })
  const desk = parseSeedOutput(runSeedScript('seed_e2e_paper_desk.py'))
  runSeedScript('seed_e2e_paused_run.py')
  const token = await tokenFor(E2E_USERS.pm)
  const created = await api<{ versions: Array<{ id: string }> }>(token, '/api/v1/strategies', {
    method: 'POST',
    body: { name: `E2E contrast charts ${Date.now()}`, objective: 'E2E chart contrast seed' },
  })
  expect(created.status).toBe(201)
  const series = []
  let close = 100
  for (let i = 0; i < 80; i += 1) {
    close *= 1 + (((i * 7919) % 13) - 6) / 600
    const date = new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10)
    series.push({ date, open: close, high: close * 1.01, low: close * 0.99, close, volume: 25_000 })
  }
  const ran = await api<{ id: string }>(token, '/api/v1/backtests', {
    method: 'POST',
    body: { strategy_version_id: created.body.versions[0].id, symbol: 'E2ECHARTS', bars: series, strategy: 'always_long', as_of: series[series.length - 1].date },
  })
  expect(ran.status).toBe(201)
  const mc = await api(token, `/api/v1/backtests/${ran.body.id}/monte-carlo`, { method: 'POST', body: { n_paths: 500, seed: 7 } })
  expect(mc.status).toBe(200)
  return { analysisSymbol: bars.symbol, paperUnderlying: desk.underlying, backtestRunId: ran.body.id }
}

async function focusIndicator(page: Page, path: string): Promise<Miss | null> {
  return page.evaluate((pagePath) => {
    const p = (window as unknown as { __probe: Probe }).__probe
    const el = document.activeElement as HTMLElement | null
    if (!el || el === document.body || el.matches(':disabled')) return null
    // Next's development tools button: in `next dev` only, never in the built console.
    if (el.tagName === 'NEXTJS-PORTAL') return null
    const s = getComputedStyle(el)
    const bgs = p.behind(el.parentElement)
    const colours: { r: number; g: number; b: number; a: number }[] = []
    if (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 1) colours.push(p.rgba(s.outlineColor))
    for (const m of s.boxShadow.match(/(?:rgba?|oklch|oklab|lab|color)\([^()]*\)|#[0-9a-f]{3,8}\b/gi) ?? []) colours.push(p.rgba(m))
    if (colours.length === 0) {
      return { page: pagePath, kind: 'no focus indicator', ratio: 1, fg: '-', bg: p.hex(bgs[0]), where: p.where(el) }
    }
    const best = colours.map((c) => p.worst(c, bgs)).sort((a, b) => b.r - a.r)[0]
    if (best.r >= 3) return null
    return { page: pagePath, kind: 'focus indicator', ratio: Math.round(best.r * 100) / 100, fg: p.hex(best.fg), bg: p.hex(best.bg), where: p.where(el) }
  }, path)
}

let seeded: Seeded | null = null

test.afterAll(() => {
  if (seeded) runSeedScript('seed_e2e_screener.py', ['--remove'], { TRADINGOS_E2E_SEED: '1' })
})

for (const mode of ['dark', 'light'] as const) {
  test(`every chart, drawn with seeded data, meets WCAG AA 3:1 in ${mode} mode`, async ({ page }) => {
    test.setTimeout(600_000)
    seeded ??= await seedCharts()
    const s = seeded
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await login(page, E2E_USERS.admin)
    await page.evaluate((m) => localStorage.setItem('tradingos-theme-mode', m), mode)

    const stops: Array<{ label: string; open: () => Promise<void> }> = [
      {
        label: 'Market Analysis, every overlay',
        open: async () => {
          await page.goto(`/analysis?tab=technical&symbol=${s.analysisSymbol}`)
          await expect(page.getByRole('heading', { name: 'RSI(14)' })).toBeVisible({ timeout: 30_000 })
          const bollinger = page.getByRole('button', { name: 'Bollinger', exact: true })
          if ((await bollinger.getAttribute('aria-pressed')) !== 'true') await bollinger.click()
        },
      },
      {
        label: 'Screener order-block chart',
        open: async () => {
          await page.goto('/screener/chart?symbol=E2EUPA')
          await expect(page.locator('svg.screener-svg')).toBeVisible({ timeout: 30_000 })
        },
      },
      {
        label: 'Backtest equity and Monte Carlo',
        open: async () => {
          await page.goto('/backtests')
          await page.locator('select.backtest-select').nth(1).selectOption(s.backtestRunId)
          await expect(page.getByText('95th percentile drawdown')).toBeVisible({ timeout: 30_000 })
        },
      },
      {
        label: 'Paper desk payoff',
        open: async () => {
          await page.goto('/paper-trading')
          const lane = page.getByTestId(`lane-${s.paperUnderlying}`)
          await lane.getByRole('button', { name: new RegExp(`${s.paperUnderlying} credit spread`) }).click()
          await lane.getByRole('tab', { name: 'Payoff' }).click()
          await expect(lane.getByRole('img', { name: /Payoff at expiry/ })).toBeVisible()
        },
      },
      {
        label: 'Mission Control trend',
        open: async () => {
          await page.goto('/mission-control')
          await expect(page.locator('svg.recharts-surface').first()).toBeVisible({ timeout: 30_000 })
        },
      },
    ]

    const all: Miss[] = []
    const empty: string[] = []
    for (const stop of stops) {
      await stop.open()
      await page.waitForTimeout(1_500) // charts animate in; reduced motion shortens it
      await installProbe(page)
      const result = await chartMarks(page, stop.label)
      if (result.checked === 0) empty.push(stop.label)
      all.push(...result.found)
    }
    expect(empty, 'every stop drew marks to judge').toEqual([])
    expect([...new Set(all.map((m) => `${m.page}: ${m.kind} ${m.ratio}:1 < 3 (${m.fg} on ${m.bg}) ${m.where}`))]).toEqual([])
  })

  test(`charts, form controls and focus meet WCAG AA 3:1 in ${mode} mode`, async ({ page }) => {
    test.setTimeout(600_000)
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await login(page, E2E_USERS.admin)
    await page.evaluate((m) => localStorage.setItem('tradingos-theme-mode', m), mode)
    const all: Miss[] = []
    let checked = 0
    for (const path of PAGES) {
      await page.goto(path)
      await expect(page.getByRole('button', { name: E2E_USERS.admin.email, exact: true })).toBeVisible({ timeout: 30_000 })
      await expect.poll(() => page.evaluate(() => document.documentElement.getAttribute('data-palette'))).toBe(
        mode === 'light' ? 'light' : 'nominal',
      )
      await page.waitForTimeout(2_000)
      await installProbe(page)
      const result = await graphicsAndControls(page, path)
      checked += result.checked
      all.push(...result.found)
      await page.locator('body').click({ position: { x: 1, y: 1 } })
      for (let i = 0; i < TAB_STOPS; i++) {
        await page.keyboard.press('Tab')
        const miss = await focusIndicator(page, path)
        if (miss) all.push(miss)
      }
    }
    expect(checked).toBeGreaterThan(50) // the probe saw charts and controls, not an empty shell
    const lines = [...new Set(all.map((m) => `${m.page} ${m.kind} ${m.ratio}:1 < 3 (${m.fg} on ${m.bg}) ${m.where}`))]
    expect(lines).toEqual([])
  })
}
