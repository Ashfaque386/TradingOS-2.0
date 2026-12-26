import { expect, test, type Page } from '@playwright/test'
import { PAGES, emptyPages, fillPages, marketOpen } from './pages'
import { E2E_USERS, login } from './utils'

// Every page lays out from a phone (390 px) to a wide screen (1920 px) without these faults. The themes
// change colours only, so one theme is enough here:
//
// - the page scrolling sideways (wider than the window);
// - content running off the right edge of the window, unless it is inside a container made to scroll
//   sideways (the wide tables are);
// - content sticking out of its panel: an element that crosses the edge of the nearest ancestor that
//   draws a border or a background by more than 2 px, with nothing in between clipping or scrolling it
//   (a form wider than its card, seen on the Orders page at 1280 px);
// - a control cut off: an input, select, text area, button or link that an ancestor hiding its
//   overflow cuts by more than 2 px, so part of it cannot be seen or reached;
// - a control over what is beside it: a button or a box to type in that is wider than what holds it,
//   so it covers the end of the words next to it (the Change buttons of the risk limits did);
// - words or a figure cut off: text that a box hiding its overflow cuts at the side, so ₹1,234 reads
//   as ₹1,23. (An ellipsis says that there is more, so text ending in one is left alone.);
// - something to scroll sideways where there is room for all of it: a row of choices at any width, and
//   from 1024 px up anything else, such as a table whose last column is out of sight;
// - a list that keeps the scroll to itself: at its end the page has to scroll on under the pointer
//   (only a dialog or the search box over the page may hold it);
// - text smaller than 12 px.
//
// Hidden elements, fixed-position ones (menus, the mobile bar) and screen-reader-only text are left out.

const WIDTHS = [
  { width: 390, height: 844 },
  { width: 768, height: 1024 },
  { width: 1024, height: 768 },
  { width: 1200, height: 800 },
  { width: 1440, height: 900 },
  { width: 1920, height: 1080 },
]
const TOLERANCE = 2

async function faults(page: Page, label: string): Promise<string[]> {
  return page.evaluate(
    ({ label, tolerance }) => {
      // What is folded away is laid out only once it is open, and a person will open it.
      for (const fold of Array.from(document.querySelectorAll('details'))) fold.open = true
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

        if (parseFloat(s.fontSize) < 11.99 && Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent?.trim())) {
          out.push(`${label}: text of ${s.fontSize}: ${where(el)}`)
        }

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

        // A control wider than the box that holds it lies over its neighbour.
        if (el.matches('input, select, textarea, button, a.btn') && el.parentElement && s.position !== 'absolute' && parseFloat(s.marginLeft) >= 0 && parseFloat(s.marginRight) >= 0 && !clips(getComputedStyle(el.parentElement))) {
          const hb = el.parentElement.getBoundingClientRect()
          const over = Math.max(hb.left - box.left, box.right - hb.right)
          if (hb.width >= 1 && over > tolerance) out.push(`${label}: a control lies ${Math.round(over)} px over what is beside it: ${where(el)}`)
        }

        // Words or a figure cut off at the side by a box that hides what overflows it.
        const words = Array.from(el.childNodes).filter((n) => n.nodeType === 3 && n.textContent?.trim())
        if (words.length && s.textOverflow !== 'ellipsis') {
          const range = document.createRange()
          range.setStart(words[0], 0)
          range.setEnd(words[words.length - 1], words[words.length - 1].textContent?.length ?? 0)
          const text = range.getBoundingClientRect()
          for (let e: Element | null = el; e && e !== document.body; e = e.parentElement) {
            const es = getComputedStyle(e)
            if (es.position === 'fixed' || es.textOverflow === 'ellipsis' || ['auto', 'scroll'].includes(es.overflowX)) break
            if (['hidden', 'clip'].includes(es.overflowX)) {
              const cb = e.getBoundingClientRect()
              const cut = text.right - cb.right
              // A box of one pixel holds words for screen readers only (the folded sidebar's names).
              if (cb.width > 1.5 && cut > tolerance) out.push(`${label}: "${el.textContent?.trim().slice(0, 20)}" is cut ${Math.round(cut)} px by ${where(e)}`)
              break
            }
          }
        }

        // A list that stops the page from scrolling on when it reaches its end.
        if (el.closest('main') && ['auto', 'scroll'].includes(s.overflowY) && s.overscrollBehaviorY !== 'auto') {
          out.push(`${label}: the page stops scrolling at the end of ${where(el)}`)
        }

        // Something to scroll sideways where all of it should show.
        if (['auto', 'scroll'].includes(s.overflowX) && el.closest('main') && (vw >= 1000 || el.matches('.seg')) && el.scrollWidth - el.clientWidth > tolerance) {
          out.push(`${label}: ${el.scrollWidth - el.clientWidth} px has to be scrolled to sideways: ${where(el)}`)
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

let filled: string[] = []
test.beforeAll(() => {
  filled = fillPages()
})
test.afterAll(emptyPages)

for (const size of WIDTHS) {
  test(`every page lays out at ${size.width} px`, async ({ page }) => {
    test.setTimeout(900_000)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await login(page, E2E_USERS.admin)
    const all: string[] = []
    await page.setViewportSize(size)
    const look = async (path: string) => {
      await page.goto(path)
      await expect(page.locator('main, [role="main"]').first()).toBeVisible({ timeout: 30_000 })
      await page.waitForTimeout(1_500) // let the page's own requests fill it
      all.push(...(await faults(page, `${size.width}px ${path}`)))
    }
    for (const path of [...PAGES, ...filled]) await look(path)
    await marketOpen(page)
    await look('/')
    // One line per fault and place: a repeated row (a table of 50) shows once.
    expect([...new Set(all)]).toEqual([])
  })
}
