// Which theme shows: Midnight, Espresso, Light or High contrast, or whatever the operating system is set
// to. The colours are in styles/themes.css; this decides which block of them is on <html data-theme>.
//
// What is saved is a mode (follow the system, dark or light) and which dark theme to use when dark, so
// that Follow system can go from Light by day to the dark theme last picked. Choices saved by the
// console before 24 December 2026 carry over: its Contrast palette is High contrast, its Light is Light,
// and the four that differed only in one accent colour are Midnight.
//
// The same rules run twice: here, for React, and in `startScript()`, which the root layout puts in <head>
// so the right theme is on <html> before the first paint. The logic spec runs the script against the same
// cases as these functions, so the two cannot drift apart.

export const THEME_MODES = ['system', 'dark', 'light'] as const
export type ThemeMode = (typeof THEME_MODES)[number]

export const LIGHT_THEME = 'light'
export const DARK_THEMES = ['midnight', 'espresso', 'contrast'] as const
export type DarkTheme = (typeof DARK_THEMES)[number]
export type Theme = DarkTheme | typeof LIGHT_THEME

export const DEFAULT_MODE: ThemeMode = 'dark'
export const DEFAULT_DARK_THEME: DarkTheme = 'midnight'

/** What the older palettes are now. */
export const OLD_PALETTES: Record<string, DarkTheme> = {
  nominal: 'midnight',
  caution: 'midnight',
  risk: 'midnight',
  neutral: 'midnight',
}

export const MODE_KEY = 'tradingos-theme-mode'
export const DARK_THEME_KEY = 'tradingos-dark-palette'
/** Where the console kept its palette before it had a light mode. Read, no longer written. */
export const OLD_PALETTE_KEY = 'tradingos-palette'
/** Whether the sidebar is folded to its icons. */
export const MENU_KEY = 'tradingos-menu-folded'

export const SYSTEM_LIGHT_QUERY = '(prefers-color-scheme: light)'

/** What a person picks from: one list, each a mode and (for a dark one) a theme. */
export const THEME_CHOICES = [
  { id: 'system', label: 'Follow system' },
  { id: 'midnight', label: 'Midnight' },
  { id: 'espresso', label: 'Espresso' },
  { id: 'light', label: 'Light' },
  { id: 'contrast', label: 'High contrast' },
] as const
export type ThemeChoice = (typeof THEME_CHOICES)[number]['id']

export type StoredTheme = { mode: ThemeMode; dark: DarkTheme }

function isMode(value: string | null): value is ThemeMode {
  return value !== null && (THEME_MODES as readonly string[]).includes(value)
}

/** The dark theme a saved value means, whichever build saved it; null for anything else. */
function darkOf(value: string | null): DarkTheme | null {
  if (value === null) return null
  if ((DARK_THEMES as readonly string[]).includes(value)) return value as DarkTheme
  return Object.hasOwn(OLD_PALETTES, value) ? OLD_PALETTES[value] : null
}

/** The saved choice, from a reader that returns null for a missing or unreadable key. Bad values fall
 * back to the defaults rather than breaking the page. */
export function storedTheme(read: (key: string) => string | null): StoredTheme {
  const mode = read(MODE_KEY)
  const old = read(OLD_PALETTE_KEY)
  return {
    mode: isMode(mode) ? mode : old === LIGHT_THEME ? 'light' : DEFAULT_MODE,
    dark: darkOf(read(DARK_THEME_KEY)) ?? darkOf(old) ?? DEFAULT_DARK_THEME,
  }
}

/** The theme to show. */
export function themeFor(stored: StoredTheme, systemPrefersLight: boolean): Theme {
  const light = stored.mode === 'light' || (stored.mode === 'system' && systemPrefersLight)
  return light ? LIGHT_THEME : stored.dark
}

/** Which entry of the list a saved choice is. */
export function choiceOf(stored: StoredTheme): ThemeChoice {
  return stored.mode === 'dark' ? stored.dark : stored.mode
}

/** What picking an entry saves. The dark theme is kept when Light or Follow system is picked. */
export function pick(choice: ThemeChoice, current: StoredTheme): StoredTheme {
  if (choice === 'system' || choice === 'light') return { ...current, mode: choice }
  return { mode: 'dark', dark: choice }
}

/** The <head> script: the same rules as `storedTheme` and `themeFor`, in plain ES5, setting
 * `data-theme`, `data-theme-mode` and `data-menu` on <html>. Built only from the constants above (no
 * user input), and it carries the page's CSP nonce, as every script must. */
export function startScript(): string {
  const dark: Record<string, DarkTheme> = { ...OLD_PALETTES }
  for (const theme of DARK_THEMES) dark[theme] = theme
  const c = JSON.stringify({
    modes: THEME_MODES,
    dark,
    light: LIGHT_THEME,
    defMode: DEFAULT_MODE,
    defDark: DEFAULT_DARK_THEME,
    mk: MODE_KEY,
    dk: DARK_THEME_KEY,
    pk: OLD_PALETTE_KEY,
    fk: MENU_KEY,
    q: SYSTEM_LIGHT_QUERY,
  })
  return (
    '(function(){var c=' +
    c +
    ';function r(k){try{return window.localStorage.getItem(k)}catch(e){return null}}' +
    'function d(v){return v!==null&&Object.prototype.hasOwnProperty.call(c.dark,v)?c.dark[v]:null}' +
    'var m=r(c.mk),p=r(c.pk);' +
    'var mode=m!==null&&c.modes.indexOf(m)>=0?m:p===c.light?"light":c.defMode;' +
    'var sys=false;try{sys=window.matchMedia(c.q).matches}catch(e){}' +
    'var t=(mode==="light"||(mode==="system"&&sys))?c.light:(d(r(c.dk))||d(p)||c.defDark);' +
    'var h=document.documentElement;h.setAttribute("data-theme",t);h.setAttribute("data-theme-mode",mode);' +
    'h.setAttribute("data-menu",r(c.fk)==="true"?"folded":"open");' +
    '})()'
  )
}
