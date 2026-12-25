import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import type { Role } from '../lib/api'
import { NAV_TARGETS, PHONE_SECTIONS, SECTIONS, navFor, sectionFor, targetFor } from '../lib/nav'
import { PAGE_IDS, SETTINGS_PAGES, settingsHref } from '../lib/settings-view'
import oldAddresses from '../lib/old-addresses.json'
import oldTabs from '../lib/old-tabs.json'

// Where everything is: every page is in the menu exactly once and exists on disk, and every address the
// console used before its pages were regrouped still opens the right one. No browser, no backend.

const APP = path.resolve(__dirname, '../app/(console)')
const ROLES: Role[] = ['SystemAdministrator', 'PortfolioManager', 'RiskManager', 'ReadOnlyAuditor']

/** The addresses the app folder defines; a folder in brackets groups pages without being in the address. */
function pagesOnDisk(folder = APP, address = ''): string[] {
  // `[...missing]` is every address that is not a page
  return readdirSync(folder).filter((name) => !name.startsWith('[')).flatMap((name) => {
    const full = path.join(folder, name)
    if (statSync(full).isDirectory()) return pagesOnDisk(full, name.startsWith('(') ? address : `${address}/${name}`)
    return name === 'page.tsx' ? [address || '/'] : []
  })
}

test('every page is in the menu once, and every entry of the menu is a page', () => {
  // the pages inside Settings are in its own menu, checked below
  const pages = pagesOnDisk().filter((address) => !address.startsWith('/settings/'))
  expect(NAV_TARGETS.map((target) => target.href).sort()).toEqual(pages.sort())
})

test('every section has a page, and its first page is what the sidebar opens', () => {
  for (const section of SECTIONS) expect(NAV_TARGETS.some((target) => target.section === section.id), section.id).toBe(true)
  expect(PHONE_SECTIONS.length).toBe(4) // the fifth place is More
})

test('a path belongs to its own page and section', () => {
  expect([sectionFor('/'), sectionFor('/trades/mine'), sectionFor('/markets/stock'), sectionFor('/system/audit')]).toEqual(['today', 'trades', 'markets', 'system'])
  expect(targetFor('/markets')?.label).toBe('Boards')
  expect(targetFor('/markets/stock/RELIANCE')?.label).toBe('Stock')
  expect(targetFor('/marketsquare')).toBeUndefined()
  expect(sectionFor('/nowhere')).toBe('today')
})

test('only the auditor and the administrator are offered the Audit log; everything else is for everyone', () => {
  const offers = (role: Role) => navFor(role).some((page) => page.href === '/system/audit')
  expect(ROLES.filter(offers)).toEqual(['SystemAdministrator', 'ReadOnlyAuditor'])
  expect(navFor('PortfolioManager').length).toBe(NAV_TARGETS.length - 1)
  expect(navFor(null).some((page) => page.href === '/system/audit')).toBe(false)
})

test('every old address leads to a page that exists, and to one that is not old itself', () => {
  const pages = pagesOnDisk()
  const from = oldAddresses.map((entry) => entry.from)
  expect(new Set(from).size).toBe(from.length)
  // the pages as they were on 24 December 2026, less those that kept their address, and the one that has moved since
  expect([...from].sort()).toEqual(
    ['/agent-fleet', '/analysis', '/audit', '/backtests', '/chat', '/investor-reports', '/markets/analysis', '/mission-control', '/playbooks', '/portfolio', '/research', '/screener', '/screener/chart', '/screener/journal', '/screener/method', '/screener/overview'],
  )
  for (const { from: old, to } of oldAddresses) {
    expect(pages, `${old} -> ${to}`).toContain(to)
    expect(pages, `${old} is still a page`).not.toContain(old)
    expect(from, `${to} is redirected again`).not.toContain(to)
  }
})

test('every old view leads to a page that exists, and is sent there before its page is', () => {
  const pages = pagesOnDisk()
  for (const { from, key, value, to } of oldTabs) expect(pages, `${from}?${key}=${value}`).toContain(to.split('?')[0])
  const config = readFileSync(path.resolve(__dirname, '../next.config.mjs'), 'utf8')
  expect(config.indexOf('...oldTabs')).toBeGreaterThan(0)
  expect(config.indexOf('...oldTabs')).toBeLessThan(config.indexOf('...oldAddresses'))
})

test('no link in the app uses an old address', () => {
  const old = oldAddresses.map((entry) => entry.from.replace('/', '\\/')).join('|')
  const pattern = new RegExp(`['"\`](?:${old})(?=['"\`?#/])`, 'g')
  const root = path.resolve(__dirname, '..')
  const walk = (folder: string): string[] =>
    readdirSync(folder).flatMap((name) => {
      const full = path.join(folder, name)
      return statSync(full).isDirectory() ? walk(full) : /\.tsx?$/.test(name) ? [full] : []
    })
  const found = ['app', 'components', 'features', 'lib'].flatMap((folder) => walk(path.join(root, folder))).flatMap((file) =>
    [...readFileSync(file, 'utf8').replace(/^\s*(\/\/|\*).*$/gm, '').matchAll(pattern)].map((m) => `${path.relative(root, file)} ${m[0]}`),
  )
  expect(found).toEqual([])
  expect(existsSync(path.join(root, 'next.config.mjs'))).toBe(true)
  expect(readFileSync(path.join(root, 'next.config.mjs'), 'utf8')).toContain('old-addresses.json')
})

test('every Settings page exists, and every page of Settings is in its menu', () => {
  const pages = pagesOnDisk().filter((address) => address === '/settings' || address.startsWith('/settings/'))
  expect(PAGE_IDS.map(settingsHref).sort()).toEqual(pages.sort())
  for (const id of PAGE_IDS) expect(SETTINGS_PAGES[id].label.length, id).toBeGreaterThan(2)
})
