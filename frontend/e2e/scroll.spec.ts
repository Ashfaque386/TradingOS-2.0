import { expect, test } from '@playwright/test'
import { E2E_USERS, login } from './utils'

// A long list scrolls where it is. Once it is at its end, the same turn of the wheel has to carry the
// page on, without the pointer being moved off the list first.

test('at the end of a list the page scrolls on, down and up', async ({ page }) => {
  await login(page, E2E_USERS.admin)
  await page.setViewportSize({ width: 1200, height: 560 })
  await page.goto('/settings/nse-calendar')
  const list = page.getByRole('region', { name: /^Holidays in / })
  await expect(list).toBeVisible()
  // On its own in the middle of the window, so the pointer is over it before and after.
  await list.evaluate((el) => {
    el.style.maxHeight = '240px'
    el.scrollIntoView({ block: 'center', behavior: 'instant' })
  })
  await list.hover()

  const listAt = () => list.evaluate((el) => ({ top: el.scrollTop, end: el.scrollHeight - el.clientHeight }))
  const pageAt = () => page.evaluate(() => window.scrollY)
  const room = await page.evaluate(() => ({ above: window.scrollY, below: document.documentElement.scrollHeight - window.innerHeight - window.scrollY }))
  const { end } = await listAt()
  expect(end).toBeGreaterThan(100)
  expect(room.above).toBeGreaterThan(20)
  expect(room.below).toBeGreaterThan(20)

  // The list goes first, and the page keeps still while it does.
  const start = await pageAt()
  await page.mouse.wheel(0, 60)
  await expect.poll(async () => (await listAt()).top).toBeGreaterThan(0)
  expect(await pageAt()).toBe(start)

  await list.evaluate((el) => el.scrollTo({ top: el.scrollHeight, behavior: 'instant' }))
  await page.mouse.wheel(0, 20)
  await expect.poll(pageAt).toBeGreaterThan(start)

  await list.evaluate((el) => el.scrollTo({ top: 0, behavior: 'instant' }))
  const lower = await pageAt()
  await page.mouse.wheel(0, -20)
  await expect.poll(pageAt).toBeLessThan(lower)
})
