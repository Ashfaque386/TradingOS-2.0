import { readFileSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import { AA_GRAPHICS, AA_TEXT, type Rgba, composite, contrastRatio, parseColor } from '../lib/contrast'

// The four themes, measured from their own values (styles/themes.css), and the rule that makes them work:
// every colour in the app is one of those names. No browser, no backend; e2e/contrast.spec.ts measures
// what the pages actually draw.

const ROOT = path.resolve(__dirname, '..')
const THEMES_CSS = readFileSync(path.join(ROOT, 'styles/themes.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
const THEMES = ['midnight', 'espresso', 'light', 'contrast']

function tokens(theme: string): Record<string, string> {
  const start = THEMES_CSS.indexOf(`[data-theme='${theme}'] {`)
  if (start < 0) throw new Error(`no block for ${theme}`)
  const body = THEMES_CSS.slice(THEMES_CSS.indexOf('{', start) + 1, THEMES_CSS.indexOf('}', start))
  return Object.fromEntries([...body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]))
}

const SURFACES = ['--page', '--side', '--panel', '--raised']
const TEXT = ['--ink', '--ink-2', '--ink-3', '--accent', '--accent-2', '--up', '--down', '--warn', '--info']
const SERIES = ['--series-1', '--series-2', '--series-3', '--series-4', '--series-5']

test('every theme sets the same names, so none falls back to another theme\'s colour', () => {
  const names = Object.keys(tokens('midnight')).sort()
  expect(names).toEqual(expect.arrayContaining([...SURFACES, ...TEXT, ...SERIES, '--line', '--edge', '--on-accent', '--shadow']))
  for (const theme of THEMES) expect(Object.keys(tokens(theme)).sort(), theme).toEqual(names)
})

for (const theme of THEMES) {
  const t = tokens(theme)
  const colour = (name: string): Rgba => {
    const parsed = parseColor(t[name] ?? '')
    if (!parsed) throw new Error(`${theme} ${name} is not a literal colour: ${t[name]}`)
    return parsed
  }

  test(`${theme}: text reads at 4.5:1 or better on every surface`, () => {
    for (const surface of SURFACES) {
      for (const name of TEXT) {
        const ratio = contrastRatio(colour(name), colour(surface))
        expect(ratio, `${name} on ${surface}: ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(AA_TEXT)
      }
    }
    expect(contrastRatio(colour('--on-accent'), colour('--accent')), 'text on the accent').toBeGreaterThanOrEqual(AA_TEXT)
  })

  test(`${theme}: a colour reads on its own faint wash (tags, notices)`, () => {
    for (const name of ['--accent', '--accent-2', '--up', '--down', '--warn', '--info']) {
      const wash = composite({ ...colour(name), a: 0.15 }, colour('--panel'))
      const ratio = contrastRatio(colour(name), wash)
      expect(ratio, `${name} on its wash: ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(AA_TEXT)
    }
  })

  test(`${theme}: chart lines and control outlines stand out at 3:1`, () => {
    for (const surface of ['--page', '--panel']) {
      for (const name of [...SERIES, '--edge']) {
        const ratio = contrastRatio(colour(name), colour(surface))
        expect(ratio, `${name} on ${surface}: ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(AA_GRAPHICS)
      }
    }
  })
}

function files(folder: string, extensions: string[]): string[] {
  return readdirSync(path.join(ROOT, folder)).flatMap((name) => {
    const relative = `${folder}/${name}`
    if (statSync(path.join(ROOT, relative)).isDirectory()) return files(relative, extensions)
    return extensions.some((extension) => name.endsWith(extension)) ? [relative] : []
  })
}

/** Comments out, line breaks kept, so a finding names its line. */
const withoutComments = (text: string) => text.replace(/\/\*[\s\S]*?\*\/|(?<=^|\s)\/\/.*$/gm, (c) => c.replace(/[^\n]/g, ''))

function findings(list: string[], pattern: RegExp): string[] {
  return list.flatMap((file) =>
    withoutComments(readFileSync(path.join(ROOT, file), 'utf8'))
      .split('\n')
      .flatMap((line, i) => [...line.matchAll(pattern)].map((m) => `${file}:${i + 1} ${m[0]}`)),
  )
}

const LITERAL = /#[0-9a-f]{3,8}\b(?![\w-])|\b(?:rgba?|hsla?|oklch|oklab)\(/gi
const TAILWIND = /\b(?:text|bg|border|fill|stroke|ring|from|to|via|divide|outline|shadow)-(?:slate|gray|zinc|neutral|stone|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|red|orange|amber|yellow|lime|green|emerald|teal|white|black)\b/g

// The browser's own bar takes a colour before any stylesheet loads: app/layout.tsx names two themes' page
// colours for it, and a chart library's defaults are matched by value to be replaced.
const MAY_WRITE_A_COLOUR = ['app/layout.tsx', 'components/ui/chart.tsx']

test('no stylesheet but themes.css writes a colour', () => {
  const sheets = files('styles', ['.css']).filter((file) => file !== 'styles/themes.css')
  expect(sheets.length).toBeGreaterThan(3)
  expect(findings(sheets, LITERAL)).toEqual([])
})

test('no page or component writes a colour, or names one of Tailwind\'s', () => {
  const code = ['app', 'components', 'features', 'lib'].flatMap((folder) => files(folder, ['.ts', '.tsx']))
  expect(code.length).toBeGreaterThan(100)
  expect(findings(code, TAILWIND)).toEqual([])
  // `#engine-alerts` and `#page` are addresses; a colour is hex digits only
  expect(findings(code.filter((file) => !MAY_WRITE_A_COLOUR.includes(file)), LITERAL)).toEqual([])
})

test('every colour name used is one that themes.css defines', () => {
  const all = [...files('styles', ['.css']), ...['app', 'components', 'features', 'lib'].flatMap((folder) => files(folder, ['.ts', '.tsx']))]
  const text = all.map((file) => withoutComments(readFileSync(path.join(ROOT, file), 'utf8'))).join('\n')
  const defined = new Set([...text.matchAll(/(--[\w-]+)['"]?\s*:/g)].map((m) => m[1]))
  const used = new Set([...text.matchAll(/var\((--[\w-]+)/g)].map((m) => m[1]))
  // set by the font loader and by Tailwind
  const elsewhere = ['--font-sans']
  expect([...used].filter((name) => !defined.has(name) && !elsewhere.includes(name))).toEqual([])
})

test('nothing is set smaller than 12px', () => {
  const sheets = files('styles', ['.css'])
  const small: string[] = []
  for (const file of sheets) {
    const text = withoutComments(readFileSync(path.join(ROOT, file), 'utf8'))
    for (const m of text.matchAll(/(?:font-size:\s*|font:[^;}]*?\s|--t\d:\s*)(\d*\.?\d+)(rem|px)/g)) {
      if (Number(m[1]) * (m[2] === 'rem' ? 16 : 1) < 12) small.push(`${file} ${m[0].trim()}`)
    }
  }
  expect(small).toEqual([])
  const code = ['app', 'components', 'features'].flatMap((folder) => files(folder, ['.tsx']))
  expect(findings(code, /\btext-\[(?:\d|1[01])(?:\.\d+)?px\]/g)).toEqual([])
})
