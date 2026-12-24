import { expect, test } from '@playwright/test'
import { readChoice, readFlag, writeSetting } from '../lib/safe-storage'
import { parseSenderIds } from '../lib/notification-senders'

// The browser's saved preferences are not trusted.

const THEMES = ['midnight', 'espresso', 'contrast'] as const

function memoryStore(initial: Record<string, string> = {}) {
  const data = { ...initial }
  return {
    data,
    getItem: (key: string) => (key in data ? data[key] : null),
    setItem: (key: string, value: string) => {
      data[key] = value
    },
  }
}

test('a saved theme that is not one of ours falls back to the default', () => {
  expect(readChoice('p', THEMES, 'midnight', memoryStore({ p: 'contrast' }))).toBe('contrast')
  expect(readChoice('p', THEMES, 'midnight', memoryStore({ p: 'hot-pink' }))).toBe('midnight')
  expect(readChoice('p', THEMES, 'midnight', memoryStore())).toBe('midnight')
})

test('a saved flag is true or false, and anything else is the default', () => {
  expect(readFlag('f', false, memoryStore({ f: 'true' }))).toBe(true)
  expect(readFlag('f', true, memoryStore({ f: 'false' }))).toBe(false)
  expect(readFlag('f', true, memoryStore({ f: '{"oops":' }))).toBe(true) // used to be JSON.parse'd and throw
})

test('storage that throws, or is missing, never breaks reading or writing', () => {
  const broken = {
    getItem: () => {
      throw new Error('blocked')
    },
    setItem: () => {
      throw new Error('blocked')
    },
  }
  expect(readChoice('p', THEMES, 'espresso', broken)).toBe('espresso')
  expect(readFlag('f', true, broken)).toBe(true)
  expect(() => writeSetting('p', 'contrast', broken)).not.toThrow()
  expect(readChoice('p', THEMES, 'espresso', null)).toBe('espresso')
  expect(() => writeSetting('p', 'contrast', null)).not.toThrow()
})

test('a setting is saved as text and read back', () => {
  const store = memoryStore()
  writeSetting('f', true, store)
  expect(readFlag('f', false, store)).toBe(true)
})

test('sender IDs are split on commas and spaces, trimmed, and not repeated', () => {
  expect(parseSenderIds('123, 456 789;123')).toEqual(['123', '456', '789'])
  expect(parseSenderIds('  ')).toEqual([])
})
