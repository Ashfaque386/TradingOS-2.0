import { readFileSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'

// No feature is dropped by moving screens about: every server call in lib/api is used by some screen,
// except the ones named here, which nothing used before the redesign began (24 December 2026) either.
// A call that loses its last user fails this until the screen is put back or the call is removed too.

const ROOT = path.resolve(__dirname, '..')
const NOT_USED_BY_A_SCREEN = [
  // The helpers every other call is made with.
  'apiDelete', 'apiGet', 'apiGetPage', 'apiPatch', 'apiPost', 'apiPut', 'getAccessToken', 'onConfigVersion',
  // Calls no screen has made since before the redesign.
  'getPlaybookBacktest', 'getResearchStudy', 'getScreenerStatus', 'listRiskLimits',
]

function sources(folder: string): string[] {
  return readdirSync(folder).flatMap((name) => {
    const full = path.join(folder, name)
    if (statSync(full).isDirectory()) return sources(full)
    return /\.tsx?$/.test(name) ? [full] : []
  })
}

test('every server call the app has is still made by a screen', () => {
  const api = sources(path.join(ROOT, 'lib/api')).map((file) => readFileSync(file, 'utf8'))
  const calls = api.flatMap((source) =>
    [...source.matchAll(/^export (?:(?:async )?function (\w+)|const (\w+)\s*=\s*(?:async\s*)?(?:<[^>]*>)?\()/gm)].map((m) => m[1] ?? m[2]),
  )
  expect(calls.length).toBeGreaterThan(150) // the pattern found them

  const screens = ['app', 'features', 'components', 'lib']
    .flatMap((folder) => sources(path.join(ROOT, folder)))
    .filter((file) => !file.startsWith(path.join(ROOT, 'lib/api')))
    .map((file) => readFileSync(file, 'utf8'))
    .join('\n')
  const words = new Set(screens.match(/\w+/g))
  expect(calls.filter((name) => !words.has(name)).sort()).toEqual([...NOT_USED_BY_A_SCREEN].sort())
})
