// Light or dark (Screener gaps plan, P4): which palette the console shows, from the choice saved in the
// browser and, in `system` mode, the operating system's setting.
//
// The palettes themselves are unchanged (styles/globals.css, every token checked at WCAG AA by
// e2e/screener-logic.spec.ts): light mode is the Light palette, dark mode is the dark palette last picked
// (Nominal, Caution, Risk, Neutral or Contrast). Choices saved before the switch existed keep working: a
// saved Light palette reads as light mode, any other saved palette as dark mode with that palette.
//
// The same rules run twice: here, for React, and in `themeScript()`, which the root layout puts in <head>
// so the right palette is on <html> before the first paint (no dark flash for a light user). The logic
// spec runs the script against the same cases as these functions, so the two cannot drift apart.

export const THEME_MODES = ['system', 'dark', 'light'] as const
export type ThemeMode = (typeof THEME_MODES)[number]

export const LIGHT_PALETTE = 'light'
export const DARK_PALETTES = ['nominal', 'caution', 'risk', 'neutral', 'contrast'] as const
export type DarkPalette = (typeof DARK_PALETTES)[number]

export const DEFAULT_MODE: ThemeMode = 'dark' // the console as it has always looked, until someone switches
export const DEFAULT_DARK_PALETTE: DarkPalette = 'nominal'

export const MODE_KEY = 'tradingos-theme-mode'
export const DARK_PALETTE_KEY = 'tradingos-dark-palette'
/** Saved before the switch existed; still written, so an older build reads a sensible palette. */
export const PALETTE_KEY = 'tradingos-palette'

export const SYSTEM_LIGHT_QUERY = '(prefers-color-scheme: light)'

export type StoredTheme = { mode: ThemeMode; dark: DarkPalette }

function isMode(value: string | null): value is ThemeMode {
  return value !== null && (THEME_MODES as readonly string[]).includes(value)
}

function isDark(value: string | null): value is DarkPalette {
  return value !== null && (DARK_PALETTES as readonly string[]).includes(value)
}

/** The saved choice, from a reader that returns null for a missing or unreadable key. Bad values fall
 * back to the defaults rather than breaking the page. */
export function storedTheme(read: (key: string) => string | null): StoredTheme {
  const mode = read(MODE_KEY)
  const dark = read(DARK_PALETTE_KEY)
  const legacy = read(PALETTE_KEY)
  return {
    mode: isMode(mode) ? mode : legacy === LIGHT_PALETTE ? 'light' : isDark(legacy) ? 'dark' : DEFAULT_MODE,
    dark: isDark(dark) ? dark : isDark(legacy) ? legacy : DEFAULT_DARK_PALETTE,
  }
}

/** The palette to show. */
export function paletteFor(mode: ThemeMode, dark: DarkPalette, systemPrefersLight: boolean): string {
  const light = mode === 'light' || (mode === 'system' && systemPrefersLight)
  return light ? LIGHT_PALETTE : dark
}

export function isLightPalette(palette: string): boolean {
  return palette === LIGHT_PALETTE
}

/** What the one-click switch turns a showing palette into: always an explicit mode, never `system`. */
export function toggledMode(palette: string): ThemeMode {
  return isLightPalette(palette) ? 'dark' : 'light'
}

/** What picking a palette from the list means: Light is light mode; any other is dark mode with it. */
export function choiceForPalette(palette: string, current: StoredTheme): StoredTheme {
  if (palette === LIGHT_PALETTE) return { ...current, mode: 'light' }
  if (isDark(palette)) return { mode: 'dark', dark: palette }
  return current
}

export function modeLabel(mode: ThemeMode): string {
  return mode === 'system' ? 'Follow system' : mode === 'light' ? 'Light' : 'Dark'
}

/** The <head> script: the same rules as `storedTheme` and `paletteFor`, in plain ES5, setting
 * `data-palette` and `data-theme-mode` on <html> (the palette's CSS sets `color-scheme`). Built only from the constants above (no
 * user input), and it carries the page's CSP nonce, as every script must. */
export function themeScript(): string {
  const c = JSON.stringify({
    modes: THEME_MODES,
    darks: DARK_PALETTES,
    light: LIGHT_PALETTE,
    defMode: DEFAULT_MODE,
    defDark: DEFAULT_DARK_PALETTE,
    mk: MODE_KEY,
    dk: DARK_PALETTE_KEY,
    pk: PALETTE_KEY,
    q: SYSTEM_LIGHT_QUERY,
  })
  return (
    '(function(){var c=' +
    c +
    ';function r(k){try{return window.localStorage.getItem(k)}catch(e){return null}}' +
    'function has(a,v){return v!==null&&a.indexOf(v)>=0}' +
    'var m=r(c.mk),d=r(c.dk),p=r(c.pk);' +
    'var mode=has(c.modes,m)?m:p===c.light?"light":has(c.darks,p)?"dark":c.defMode;' +
    'var dark=has(c.darks,d)?d:has(c.darks,p)?p:c.defDark;' +
    'var sys=false;try{sys=window.matchMedia(c.q).matches}catch(e){}' +
    'var pal=(mode==="light"||(mode==="system"&&sys))?c.light:dark;' +
    'var h=document.documentElement;h.setAttribute("data-palette",pal);h.setAttribute("data-theme-mode",mode);' +
    '})()'
  )
}
