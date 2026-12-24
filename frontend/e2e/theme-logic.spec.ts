import { expect, test } from '@playwright/test'
import {
  DARK_THEMES,
  DARK_THEME_KEY,
  MENU_KEY,
  MODE_KEY,
  OLD_PALETTES,
  OLD_PALETTE_KEY,
  THEME_CHOICES,
  THEME_MODES,
  choiceOf,
  pick,
  startScript,
  storedTheme,
  themeFor,
} from '../lib/theme'

// The themes, with no browser: what a saved choice means, which theme shows, that choices saved by older
// builds carry over, and that the <head> script (which sets the theme before the first paint) follows the
// same rules as the React side for every combination.

type Saved = Partial<Record<string, string>>

function reader(saved: Saved): (key: string) => string | null {
  return (key) => saved[key] ?? null
}

/** Runs the <head> script against a stand-in document, storage and media query. */
function runScript(saved: Saved | 'throws', systemLight: boolean | 'throws'): Record<string, string> {
  const attributes: Record<string, string> = {}
  const window = {
    get localStorage() {
      if (saved === 'throws') throw new Error('storage blocked')
      return { getItem: (key: string) => saved[key] ?? null }
    },
    matchMedia: () => {
      if (systemLight === 'throws') throw new Error('no matchMedia')
      return { matches: systemLight }
    },
  }
  const document = {
    documentElement: { setAttribute: (name: string, value: string) => (attributes[name] = value) },
  }
  new Function('window', 'document', startScript())(window, document)
  return attributes
}

test.describe('a saved choice', () => {
  test('nothing saved is Midnight', () => {
    expect(storedTheme(reader({}))).toEqual({ mode: 'dark', dark: 'midnight' })
  })

  test('the palettes that differed only in an accent are Midnight now; Contrast and Light carry over', () => {
    for (const old of ['nominal', 'caution', 'risk', 'neutral']) {
      expect(storedTheme(reader({ [MODE_KEY]: 'dark', [DARK_THEME_KEY]: old })), old).toEqual({ mode: 'dark', dark: 'midnight' })
    }
    expect(storedTheme(reader({ [MODE_KEY]: 'dark', [DARK_THEME_KEY]: 'contrast' }))).toEqual({ mode: 'dark', dark: 'contrast' })
    expect(storedTheme(reader({ [MODE_KEY]: 'light', [DARK_THEME_KEY]: 'risk' }))).toEqual({ mode: 'light', dark: 'midnight' })
  })

  test('the oldest key still counts when nothing newer is saved, and loses when something is', () => {
    expect(storedTheme(reader({ [OLD_PALETTE_KEY]: 'light' }))).toEqual({ mode: 'light', dark: 'midnight' })
    expect(storedTheme(reader({ [OLD_PALETTE_KEY]: 'contrast' }))).toEqual({ mode: 'dark', dark: 'contrast' })
    const both = { [MODE_KEY]: 'system', [DARK_THEME_KEY]: 'espresso', [OLD_PALETTE_KEY]: 'light' }
    expect(storedTheme(reader(both))).toEqual({ mode: 'system', dark: 'espresso' })
  })

  test('hand-edited or stale values fall back to the defaults', () => {
    const saved = { [MODE_KEY]: 'sepia', [DARK_THEME_KEY]: 'light', [OLD_PALETTE_KEY]: 'neon' }
    expect(storedTheme(reader(saved))).toEqual({ mode: 'dark', dark: 'midnight' })
    // a name every object has must not be read as a theme
    expect(storedTheme(reader({ [DARK_THEME_KEY]: 'constructor' })).dark).toBe('midnight')
  })
})

test.describe('the theme that shows', () => {
  test('light is Light, dark is the chosen dark theme, whatever the operating system says', () => {
    expect(themeFor({ mode: 'light', dark: 'espresso' }, false)).toBe('light')
    expect(themeFor({ mode: 'dark', dark: 'espresso' }, true)).toBe('espresso')
  })

  test('follow system goes with the operating system', () => {
    expect(themeFor({ mode: 'system', dark: 'contrast' }, true)).toBe('light')
    expect(themeFor({ mode: 'system', dark: 'contrast' }, false)).toBe('contrast')
  })

  test('picking from the list shows that entry as picked', () => {
    for (const { id } of THEME_CHOICES) {
      expect(choiceOf(pick(id, { mode: 'dark', dark: 'midnight' })), id).toBe(id)
    }
  })

  test('picking Light or Follow system remembers the dark theme for later', () => {
    expect(pick('light', { mode: 'dark', dark: 'espresso' })).toEqual({ mode: 'light', dark: 'espresso' })
    expect(pick('system', { mode: 'dark', dark: 'espresso' })).toEqual({ mode: 'system', dark: 'espresso' })
  })

  test('the list offers every theme once, and Follow system', () => {
    expect(THEME_CHOICES.map((c) => c.id).sort()).toEqual([...DARK_THEMES, 'light', 'system'].sort())
  })
})

test.describe('the <head> script', () => {
  const values = [...DARK_THEMES, ...Object.keys(OLD_PALETTES), 'light', 'constructor', 'garbage']
  const savedCases: Saved[] = [
    {},
    ...values.map((old) => ({ [OLD_PALETTE_KEY]: old })),
    { [MODE_KEY]: 'garbage', [DARK_THEME_KEY]: 'garbage' },
    ...THEME_MODES.flatMap((mode) => values.map((dark) => ({ [MODE_KEY]: mode, [DARK_THEME_KEY]: dark }))),
  ]

  test('sets the same theme and mode as the React side, for every saved choice and OS setting', () => {
    for (const saved of savedCases) {
      for (const systemLight of [true, false]) {
        const stored = storedTheme(reader(saved))
        expect(runScript(saved, systemLight), JSON.stringify({ saved, systemLight })).toEqual({
          'data-theme': themeFor(stored, systemLight),
          'data-theme-mode': stored.mode,
          'data-menu': 'open',
        })
      }
    }
  })

  test('folds the menu before the first paint when it was left folded', () => {
    expect(runScript({ [MENU_KEY]: 'true' }, false)['data-menu']).toBe('folded')
    expect(runScript({ [MENU_KEY]: 'yes' }, false)['data-menu']).toBe('open')
  })

  test('blocked storage or no matchMedia leaves Midnight instead of breaking', () => {
    expect(runScript('throws', 'throws')).toEqual({ 'data-theme': 'midnight', 'data-theme-mode': 'dark', 'data-menu': 'open' })
    expect(runScript({ [MODE_KEY]: 'system' }, 'throws')['data-theme']).toBe('midnight')
  })

  test('is built from constants only: nothing in it comes from a request or from storage', () => {
    expect(startScript()).toBe(startScript())
    expect(startScript()).not.toMatch(/<\/script/i)
  })
})
