import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// WCAG 2.1 AA text contrast (1.4.3) on what the pages actually draw, in the console's default (dark)
// palette. The colour-token test (e2e/screener-logic.spec.ts) checks the tokens; this checks every
// visible text element against the opaque background behind it, so a hard-coded colour that slips
// under 4.5:1 (3:1 for large text) fails here.
//
// Measured: elements with their own text, visible, at least 2 px, not disabled (WCAG exempts inactive
// controls). Colours are read through a canvas, so oklch() and named colours come back as sRGB, and
// translucent backgrounds are composited from the page down. Text on a gradient or an image is left
// out (its background has no single colour); the count of those is reported, not judged.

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

type Miss = { page: string; text: string; ratio: number; need: number; fg: string; bg: string; where: string }

async function misses(page: Page, path: string): Promise<{ checked: number; skipped: number; found: Miss[] }> {
  return page.evaluate((pagePath) => {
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
    type Rgb = { r: number; g: number; b: number }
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
    const where = (el: Element) => {
      const parts: string[] = []
      for (let e: Element | null = el; e && parts.length < 3; e = e.parentElement) {
        const cls = (e.getAttribute('class') ?? '').split(/\s+/).filter(Boolean).slice(0, 3).join('.')
        parts.unshift(e.tagName.toLowerCase() + (cls ? `.${cls}` : ''))
      }
      return parts.join(' > ')
    }

    let checked = 0
    let skipped = 0
    const found: Miss[] = []
    for (const el of Array.from(document.querySelectorAll<HTMLElement>('body *'))) {
      const text = Array.from(el.childNodes)
        .filter((n) => n.nodeType === Node.TEXT_NODE)
        .map((n) => n.textContent!.trim())
        .join(' ')
        .trim()
      if (!text) continue
      const box = el.getBoundingClientRect()
      if (box.width < 2 || box.height < 2) continue
      const style = getComputedStyle(el)
      if (style.visibility !== 'visible' || style.display === 'none') continue
      if (el.closest(':disabled, [aria-disabled="true"], [inert]')) continue
      let opacity = 1
      for (let e: HTMLElement | null = el; e; e = e.parentElement) opacity *= Number(getComputedStyle(e).opacity)
      if (opacity < 0.1) continue

      const chain: HTMLElement[] = []
      let image = false
      for (let e: HTMLElement | null = el; e; e = e.parentElement) {
        chain.push(e)
        const s = getComputedStyle(e)
        if (s.backgroundImage !== 'none') image = true
        if (rgba(s.backgroundColor).a >= 1) break
      }
      if (image) {
        skipped++
        continue
      }
      let bg: Rgb = { r: 255, g: 255, b: 255 }
      for (const e of chain.reverse()) {
        const c = rgba(getComputedStyle(e).backgroundColor)
        if (c.a > 0) bg = over(c, bg)
      }
      const fg0 = rgba(style.color)
      const fg = over({ ...fg0, a: fg0.a * opacity }, bg)
      const size = parseFloat(style.fontSize)
      const bold = Number(style.fontWeight) >= 700
      const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5
      const r = ratio(fg, bg)
      checked++
      if (r < need) {
        found.push({ page: pagePath, text: text.slice(0, 50), ratio: Math.round(r * 100) / 100, need, fg: hex(fg), bg: hex(bg), where: where(el) })
      }
    }
    return { checked, skipped, found }
  }, path)
}

test('every page meets WCAG AA text contrast in the default palette', async ({ page }) => {
  test.setTimeout(600_000) // the dev server compiles each page the first time it is visited
  await page.setViewportSize({ width: 1280, height: 900 })
  await login(page, E2E_USERS.admin)
  const all: Miss[] = []
  let checked = 0
  for (const path of PAGES) {
    await page.goto(path)
    await expect(page.getByRole('button', { name: E2E_USERS.admin.email, exact: true })).toBeVisible({ timeout: 30_000 })
    await page.waitForTimeout(2_000) // let the page's own requests fill it
    const result = await misses(page, path)
    checked += result.checked
    all.push(...result.found)
  }
  expect(checked).toBeGreaterThan(500) // the probe saw the pages, not an empty shell
  expect(all.map((m) => `${m.page} "${m.text}" ${m.ratio}:1 < ${m.need} (${m.fg} on ${m.bg}) ${m.where}`)).toEqual([])
})
