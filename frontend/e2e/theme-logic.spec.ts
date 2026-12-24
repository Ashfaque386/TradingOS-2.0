import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import {
  DARK_PALETTES,
  DARK_PALETTE_KEY,
  MODE_KEY,
  PALETTE_KEY,
  THEME_MODES,
  choiceForPalette,
  modeLabel,
  paletteFor,
  storedTheme,
  themeScript,
  toggledMode,
} from '../lib/theme'

// The light/dark switch (Screener gaps plan, P4), with no browser: what a saved choice means, which
// palette shows, and that the <head> script (which sets the palette before the first paint) follows the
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
  new Function('window', 'document', themeScript())(window, document)
  return attributes
}

test.describe('a saved choice', () => {
  test('nothing saved is dark mode with the Nominal palette, as the console has always looked', () => {
    expect(storedTheme(reader({}))).toEqual({ mode: 'dark', dark: 'nominal' })
  })

  test('a palette saved before the switch existed keeps showing', () => {
    expect(storedTheme(reader({ [PALETTE_KEY]: 'light' }))).toEqual({ mode: 'light', dark: 'nominal' })
    expect(storedTheme(reader({ [PALETTE_KEY]: 'risk' }))).toEqual({ mode: 'dark', dark: 'risk' })
    expect(storedTheme(reader({ [PALETTE_KEY]: 'contrast' }))).toEqual({ mode: 'dark', dark: 'contrast' })
  })

  test('the saved mode and dark palette win over the older key', () => {
    const saved = { [MODE_KEY]: 'system', [DARK_PALETTE_KEY]: 'caution', [PALETTE_KEY]: 'light' }
    expect(storedTheme(reader(saved))).toEqual({ mode: 'system', dark: 'caution' })
  })

  test('hand-edited or stale values fall back to the defaults', () => {
    const saved = { [MODE_KEY]: 'sepia', [DARK_PALETTE_KEY]: 'light', [PALETTE_KEY]: 'neon' }
    expect(storedTheme(reader(saved))).toEqual({ mode: 'dark', dark: 'nominal' })
  })
})

test.describe('the palette that shows', () => {
  test('light mode is the Light palette, dark mode the chosen dark palette', () => {
    expect(paletteFor('light', 'risk', false)).toBe('light')
    expect(paletteFor('dark', 'risk', true)).toBe('risk')
  })

  test('follow system goes with the operating system', () => {
    expect(paletteFor('system', 'caution', true)).toBe('light')
    expect(paletteFor('system', 'caution', false)).toBe('caution')
  })

  test('the one-click switch always lands on an explicit mode', () => {
    expect(toggledMode('light')).toBe('dark')
    expect(toggledMode('nominal')).toBe('light')
    expect(toggledMode('contrast')).toBe('light')
  })

  test('picking Light from the list is light mode; picking a dark palette is dark mode with it', () => {
    const current = { mode: 'system' as const, dark: 'nominal' as const }
    expect(choiceForPalette('light', current)).toEqual({ mode: 'light', dark: 'nominal' })
    expect(choiceForPalette('neutral', current)).toEqual({ mode: 'dark', dark: 'neutral' })
    expect(choiceForPalette('unknown', current)).toEqual(current)
  })

  test('every mode has a name in words', () => {
    expect(THEME_MODES.map(modeLabel)).toEqual(['Follow system', 'Dark', 'Light'])
  })
})

test.describe('the <head> script', () => {
  const savedCases: Saved[] = [
    {},
    { [PALETTE_KEY]: 'light' },
    { [PALETTE_KEY]: 'caution' },
    { [PALETTE_KEY]: 'garbage' },
    { [MODE_KEY]: 'garbage', [DARK_PALETTE_KEY]: 'garbage' },
    ...THEME_MODES.flatMap((mode) =>
      [...DARK_PALETTES, 'light'].map((dark) => ({ [MODE_KEY]: mode, [DARK_PALETTE_KEY]: dark })),
    ),
  ]

  test('sets the same palette and mode as the React side, for every saved choice and OS setting', () => {
    for (const saved of savedCases) {
      for (const systemLight of [true, false]) {
        const theme = storedTheme(reader(saved))
        expect(runScript(saved, systemLight), JSON.stringify({ saved, systemLight })).toEqual({
          'data-palette': paletteFor(theme.mode, theme.dark, systemLight),
          'data-theme-mode': theme.mode,
        })
      }
    }
  })

  test('blocked storage or no matchMedia leaves the default dark palette instead of breaking', () => {
    expect(runScript('throws', 'throws')).toEqual({ 'data-palette': 'nominal', 'data-theme-mode': 'dark' })
    expect(runScript({ [MODE_KEY]: 'system' }, 'throws')).toEqual({
      'data-palette': 'nominal',
      'data-theme-mode': 'system',
    })
  })

  test('is built from constants only: nothing in it comes from a request or from storage', () => {
    expect(themeScript()).toBe(themeScript())
    expect(themeScript()).not.toMatch(/<\/script/i)
  })
})

test('the light stylesheet is generated from the current globals.css', () => {
  // scripts/build-light-palette.mjs writes styles/light-palette.generated.css from styles/globals.css; an edit
  // to globals.css without rerunning it would leave light mode out of step (exit 1 says so).
  const root = path.resolve(__dirname, '..')
  expect(() =>
    execFileSync(process.execPath, [path.join(root, 'scripts/build-light-palette.mjs'), '--check'], { cwd: root, stdio: 'pipe' }),
  ).not.toThrow()
})
