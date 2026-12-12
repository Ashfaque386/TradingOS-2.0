import { expect, test, type Page } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// Every page lays out at a phone (390 px), a tablet (768 px) and a desktop (1280 px) width, in both
// modes, without three faults:
//
// - the page scrolling sideways (wider than the window);
// - content running off the right edge of the window, unless it is inside a container made to scroll
//   sideways (the wide tables are);
// - content sticking out of its panel: an element that crosses the edge of the nearest ancestor that
//   draws a border or a background by more than 2 px, with nothing in between clipping or scrolling it
//   (a form wider than its card, seen on the Orders page at 1280 px);
// - a control cut off: an input, select, text area, button or link that an ancestor hiding its
//   overflow cuts by more than 2 px, so part of it cannot be seen or reached. (Text cut by a box that
//   hides its overflow on purpose, with an ellipsis, is not a control and is left alone.)
//
// Hidden elements, fixed-position ones (menus, the mobile bar) and screen-reader-only text are left out.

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
const WIDTHS = [
  { width: 390, height: 844 },
  { width: 768, height: 1024 },
  { width: 1280, height: 900 },
]
const TOLERANCE = 2

async function faults(page: Page, label: string): Promise<string[]> {
  return page.evaluate(
    ({ label, tolerance }) => {
      const out: string[] = []
      const vw = document.documentElement.clientWidth
      const overflow = document.documentElement.scrollWidth - vw
      if (overflow > tolerance) out.push(`${label}: the page scrolls sideways by ${overflow} px`)

      const where = (el: Element) => {
        const parts: string[] = []
        for (let e: Element | null = el; e && parts.length < 3; e = e.parentElement) {
          const cls = (e.getAttribute('class') ?? '').split(/\s+/).filter(Boolean).slice(0, 3).join('.')
          parts.unshift(e.tagName.toLowerCase() + (cls ? `.${cls}` : ''))
        }
        return parts.join(' > ')
      }
      const clips = (s: CSSStyleDeclaration) => ['hidden', 'auto', 'scroll', 'clip'].includes(s.overflowX)
      const draws = (s: CSSStyleDeclaration) =>
        (s.borderRightStyle !== 'none' && parseFloat(s.borderRightWidth) > 0) ||
        !/rgba\(0, 0, 0, 0\)|transparent/.test(s.backgroundColor) ||
        s.backgroundImage !== 'none'

      for (const el of Array.from(document.querySelectorAll<HTMLElement>('body *'))) {
        const box = el.getBoundingClientRect()
        if (box.width < 1 || box.height < 1) continue
        const s = getComputedStyle(el)
        if (s.visibility !== 'visible' || s.display === 'none' || s.position === 'fixed') continue
        if (el.closest('.sr-only, [aria-hidden="true"], svg, [hidden]') && !(el instanceof SVGSVGElement)) continue
        if (el.closest('svg') && el.tagName.toLowerCase() !== 'svg') continue

        // A control cut off by an ancestor that hides what overflows it.
        if (el.matches('input, select, textarea, button, a[href]')) {
          for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) {
            const es = getComputedStyle(e)
            if (es.position === 'fixed') break
            // Each direction on its own: a box that scrolls sideways but hides vertical overflow cuts
            // nothing a reader can scroll to sideways.
            const hidesX = ['hidden', 'clip'].includes(es.overflowX)
            const hidesY = ['hidden', 'clip'].includes(es.overflowY)
            if (hidesX || hidesY) {
              const cb = e.getBoundingClientRect()
              const cut = Math.max(
                hidesX ? Math.max(box.right - cb.right, cb.left - box.left) : 0,
                hidesY ? Math.max(box.bottom - cb.bottom, cb.top - box.top) : 0,
              )
              if (cut > tolerance) out.push(`${label}: a control is cut ${Math.round(cut)} px by ${where(e)}: ${where(el)}`)
              break
            }
            if (['auto', 'scroll'].includes(es.overflowX) || ['auto', 'scroll'].includes(es.overflowY)) break
          }
        }

        // Off the right edge of the window, outside anything that scrolls or clips sideways.
        let clipped = false
        let panel: Element | null = null
        for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) {
          const es = getComputedStyle(e)
          if (es.position === 'fixed') {
            clipped = true
            break
          }
          if (clips(es)) {
            clipped = true
            break
          }
          if (!panel && draws(es)) panel = e
        }
        if (clipped) continue
        if (box.right > vw + tolerance) {
          out.push(`${label}: runs ${Math.round(box.right - vw)} px off the window: ${where(el)}`)
          continue
        }
        // Past the edge of its panel (the nearest ancestor drawing a border or a background).
        if (panel) {
          const pb = panel.getBoundingClientRect()
          const past = Math.max(box.right - pb.right, pb.left - box.left)
          if (past > tolerance) out.push(`${label}: sticks ${Math.round(past)} px out of ${where(panel)}: ${where(el)}`)
        }
      }
      return out
    },
    { label, tolerance: TOLERANCE },
  )
}

for (const mode of ['dark', 'light'] as const) {
  test(`every page lays out at 390, 768 and 1280 px in ${mode} mode`, async ({ page }) => {
    test.setTimeout(900_000)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await login(page, E2E_USERS.admin)
    await page.evaluate((m) => localStorage.setItem('tradingos-theme-mode', m), mode)
    const all: string[] = []
    for (const size of WIDTHS) {
      await page.setViewportSize(size)
      for (const path of PAGES) {
        await page.goto(path)
        await expect(page.locator('main, [role="main"]').first()).toBeVisible({ timeout: 30_000 })
        await page.waitForTimeout(1_500) // let the page's own requests fill it
        all.push(...(await faults(page, `${size.width}px ${path}`)))
      }
    }
    // One line per fault and place: a repeated row (a table of 50) shows once.
    expect([...new Set(all)]).toEqual([])
  })
}
