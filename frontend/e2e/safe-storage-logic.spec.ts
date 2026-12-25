import { expect, test } from '@playwright/test'
import { writeSetting } from '../lib/safe-storage'
import { parseSenderIds } from '../lib/notification-senders'

// The browser's saved preferences are not trusted.

test('a choice is saved as text', () => {
  const saved: Record<string, string> = {}
  const store = { setItem: (key: string, value: string) => void (saved[key] = value) }
  writeSetting('theme', 'contrast', store)
  writeSetting('folded', true, store)
  expect(saved).toEqual({ theme: 'contrast', folded: 'true' })
})

test('storage that throws, or is missing, never breaks saving', () => {
  const broken = {
    setItem: () => {
      throw new Error('blocked')
    },
  }
  expect(() => writeSetting('theme', 'contrast', broken)).not.toThrow()
  expect(() => writeSetting('theme', 'contrast', null)).not.toThrow()
})

test('sender IDs are split on commas and spaces, trimmed, and not repeated', () => {
  expect(parseSenderIds('123, 456 789;123')).toEqual(['123', '456', '789'])
  expect(parseSenderIds('  ')).toEqual([])
})
