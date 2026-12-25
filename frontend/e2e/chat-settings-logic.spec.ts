import { readFileSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import type { LlmProviderStatus } from '../lib/api'
import { MAX_TITLE, exportFilename, providerChoices, titleProblem } from '../lib/chat-view'
import { PAGE_IDS, SETTINGS_MENU, pageAt, pagesMatching, placeOf, settingsHref } from '../lib/settings-view'

// What the Chat page and the Settings address decide, with no browser and no backend: each case states
// the answer worked out by hand.

const status = (provider: string, configured: boolean): LlmProviderStatus => ({ provider, configured, base_url: null, in_fallback_order: configured })

test.describe('a chat title', () => {
  test('is saved when it has something in it, spaces around it do not count, and a blank one is named', () => {
    expect(titleProblem('Morning check')).toBeNull()
    expect(titleProblem('  Morning check  ')).toBeNull()
    expect(titleProblem('')).toBe('A chat needs a title.')
    expect(titleProblem('   \t ')).toBe('A chat needs a title.')
  })

  test('is at most 200 characters, counted after the spaces are trimmed', () => {
    expect(MAX_TITLE).toBe(200)
    expect(titleProblem('x'.repeat(200))).toBeNull()
    expect(titleProblem(`  ${'x'.repeat(200)}  `)).toBeNull()
    expect(titleProblem('x'.repeat(201))).toBe('A title is at most 200 characters; this is 201.')
  })
})

test.describe('which provider answers a chat', () => {
  test('before the statuses are known there is auto and every provider, with no marks', () => {
    const choices = providerChoices(null)
    expect(choices[0]).toEqual({ value: '', label: 'The first model that answers' })
    expect(choices.slice(1).map((c) => c.value)).toEqual(['anthropic', 'openai', 'gemini', 'deepseek', 'huggingface', 'ollama', 'custom'])
    expect(choices.slice(1).every((c) => !c.label.includes('not set up'))).toBe(true)
    expect(choices[1].label).toBe('Anthropic')
  })

  test('a provider whose key is not saved is marked, and so is one the statuses leave out', () => {
    const choices = providerChoices([status('anthropic', true), status('openai', false)])
    const label = (value: string) => choices.find((c) => c.value === value)!.label
    expect(label('anthropic')).toBe('Anthropic')
    expect(label('openai')).toBe('OpenAI (not set up)')
    expect(label('gemini')).toBe('Google Gemini (not set up)')
    expect(choices[0].label).toBe('The first model that answers') // auto is never marked
  })
})

test('a conversation is saved under the server\'s own file name', () => {
  expect(exportFilename('abc', 'markdown')).toBe('chat_abc.md')
  expect(exportFilename('abc', 'json')).toBe('chat_abc.json')
})

test.describe('the pages of Settings', () => {
  test('each has an address of its own, and Settings opens on the first', () => {
    expect(settingsHref('trading-desk')).toBe('/settings')
    expect(settingsHref('security')).toBe('/settings/security')
    expect(PAGE_IDS).toHaveLength(13)
    for (const id of PAGE_IDS) expect(pageAt(settingsHref(id))).toBe(id)
    expect(pageAt('/settings/nonsense')).toBe('trading-desk')
  })

  test('the menu holds every page once, under the four groups, with Appearance on its own at the end', () => {
    expect(SETTINGS_MENU.map((group) => group.group)).toEqual(['Trading', 'Market data', 'Connections', 'Safety', null])
    expect(SETTINGS_MENU.flatMap((group) => group.pages)).toEqual(PAGE_IDS)
    expect(SETTINGS_MENU.at(-1)!.pages).toEqual(['appearance'])
  })

  test('are found by name or by what they used to be called', () => {
    expect(pagesMatching('backup')).toEqual(['backups'])
    expect(pagesMatching('notification channels')).toEqual(['alerts'])
    expect(pagesMatching('macro')).toEqual(['economic-calendar'])
    expect(pagesMatching('universe')).toEqual(['fo-stocks'])
    expect(pagesMatching('operating values')).toEqual(['trading-desk'])
    expect(pagesMatching('  ')).toEqual([])
    expect(pagesMatching('zebra')).toEqual([])
  })
})

test('a readiness check leads to the Settings page it names', () => {
  // every place backend/src/orchestration/readiness.py names
  const checks = readFileSync(path.resolve(__dirname, '../../backend/src/orchestration/readiness.py'), 'utf8')
  const places = [...checks.matchAll(/^\s+"(Settings > [^"]*|Risk)",$/gm)].map((m) => m[1])
  expect(places.length).toBeGreaterThan(8)
  for (const place of places) expect(placeOf(place)?.href, place).toMatch(/^\/settings/)
  expect(placeOf('Settings > Backups > Back up now')?.href).toBe('/settings/backups')
  expect(placeOf('Settings > Trading desk')?.href).toBe('/settings')
  expect(placeOf('Risk')).toEqual({ label: 'Risk limits', href: '/settings/risk-limits' })
  expect(placeOf('Somewhere else')).toBeNull()
})
