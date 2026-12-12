'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
} from 'react'
import { readFlag, writeSetting } from '@/lib/safe-storage'
import {
  DARK_PALETTE_KEY,
  DEFAULT_DARK_PALETTE,
  DEFAULT_MODE,
  MODE_KEY,
  PALETTE_KEY,
  SYSTEM_LIGHT_QUERY,
  choiceForPalette,
  paletteFor,
  storedTheme,
  toggledMode,
  type StoredTheme,
  type ThemeMode,
} from '@/lib/theme'

export const PALETTES = [
  { id: 'nominal', label: 'Nominal', color: '#06b6d4' },
  { id: 'caution', label: 'Caution', color: '#f59e0b' },
  { id: 'risk', label: 'Risk', color: '#ef4444' },
  { id: 'neutral', label: 'Neutral', color: '#94a3b8' },
  { id: 'light', label: 'Light', color: '#f5f5f5' },
  { id: 'contrast', label: 'Contrast', color: '#ffffff' },
] as const

export type PaletteId = (typeof PALETTES)[number]['id']

const ACCENTS: Record<string, string> = {
  nominal: '#06b6d4',
  caution: '#f59e0b',
  risk: '#ef4444',
  // Build Spec §21-22 WCAG 2.1 AA pass: was #6b7280 (4.17:1 against the
  // dark background as literal nav-item text -- under the 4.5:1 minimum).
  neutral: '#94a3b8',
  light: '#1f2937',
  contrast: '#ffffff',
}

type PreferencesContextValue = {
  /** The palette showing: Light in light mode, the chosen dark palette otherwise. */
  palette: string
  /** Picking a palette: Light means light mode, any other means dark mode with that palette. */
  setPalette: (palette: string) => void
  /** System (follows the OS), Dark or Light. */
  mode: ThemeMode
  setMode: (mode: ThemeMode) => void
  /** The one-click switch: light if dark is showing, dark if light is. */
  toggleTheme: () => void
  powerSave: boolean
  setPowerSave: (enabled: boolean) => void
  togglePowerSave: () => void
  prefersReducedMotion: boolean
  /** True when either the manual power-save toggle OR the OS reduced-motion setting is active. */
  reduceMotion: boolean
}

const PreferencesContext = createContext<PreferencesContextValue | null>(null)

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

export function PreferencesProvider({ children }: { children: React.ReactNode }) {
  const [theme, setTheme] = useState<StoredTheme>({ mode: DEFAULT_MODE, dark: DEFAULT_DARK_PALETTE })
  const [systemLight, setSystemLight] = useState<boolean>(false)
  // False until the saved choice has been read: until then <html> keeps what the <head> script set
  // (lib/theme.ts), so hydration never repaints a light page dark for a moment.
  const [themeRead, setThemeRead] = useState<boolean>(false)
  const [powerSave, setPowerSaveState] = useState<boolean>(false)
  const [prefersReducedMotion, setPrefersReducedMotion] = useState<boolean>(false)
  const palette = paletteFor(theme.mode, theme.dark, systemLight)

  // Read the saved choices before the first paint after hydration (and again after React's development
  // remount, which clears the attributes the <head> script set).
  useLayoutEffect(() => {
    setTheme(storedTheme(readStorage))
    try {
      setSystemLight(window.matchMedia(SYSTEM_LIGHT_QUERY).matches)
    } catch {
      setSystemLight(false)
    }
    setThemeRead(true)
    setPowerSaveState(readFlag('tradingos-power-save', false))
  }, [])

  // In `system` mode the palette follows the OS setting as it changes.
  useEffect(() => {
    const query = window.matchMedia(SYSTEM_LIGHT_QUERY)
    const update = () => setSystemLight(query.matches)
    query.addEventListener('change', update)
    return () => query.removeEventListener('change', update)
  }, [])

  // Track OS-level reduced-motion preference, independent of the manual toggle.
  useEffect(() => {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    const update = () => setPrefersReducedMotion(query.matches)
    update()
    query.addEventListener('change', update)
    return () => query.removeEventListener('change', update)
  }, [])

  // Reflect preferences onto <html> so global CSS and every route (including auth) respond.
  useLayoutEffect(() => {
    const root = document.documentElement
    if (themeRead) {
      root.setAttribute('data-palette', palette)
      root.setAttribute('data-theme-mode', theme.mode)
      root.style.setProperty('--current-accent', ACCENTS[palette] ?? ACCENTS.nominal)
    }
    root.setAttribute('data-power-save', String(powerSave))
    root.setAttribute('data-reduced-motion', String(prefersReducedMotion))
  }, [themeRead, palette, theme.mode, powerSave, prefersReducedMotion])

  const saveTheme = useCallback((next: StoredTheme) => {
    setTheme(next)
    writeSetting(MODE_KEY, next.mode)
    writeSetting(DARK_PALETTE_KEY, next.dark)
    // What an older build reads: the palette this choice shows with the OS as it is now.
    let systemPrefersLight = false
    try {
      systemPrefersLight = window.matchMedia(SYSTEM_LIGHT_QUERY).matches
    } catch {
      systemPrefersLight = false
    }
    writeSetting(PALETTE_KEY, paletteFor(next.mode, next.dark, systemPrefersLight))
  }, [])

  const setPalette = useCallback(
    (next: string) => saveTheme(choiceForPalette(next, theme)),
    [saveTheme, theme],
  )

  const setMode = useCallback(
    (mode: ThemeMode) => saveTheme({ ...theme, mode }),
    [saveTheme, theme],
  )

  const toggleTheme = useCallback(
    () => saveTheme({ ...theme, mode: toggledMode(palette) }),
    [saveTheme, theme, palette],
  )

  const setPowerSave = useCallback((enabled: boolean) => {
    setPowerSaveState(enabled)
    writeSetting('tradingos-power-save', enabled)
  }, [])

  const togglePowerSave = useCallback(() => {
    setPowerSaveState((current) => {
      const next = !current
      writeSetting('tradingos-power-save', next)
      return next
    })
  }, [])

  const value = useMemo<PreferencesContextValue>(
    () => ({
      palette,
      setPalette,
      mode: theme.mode,
      setMode,
      toggleTheme,
      powerSave,
      setPowerSave,
      togglePowerSave,
      prefersReducedMotion,
      reduceMotion: powerSave || prefersReducedMotion,
    }),
    [
      palette,
      setPalette,
      theme.mode,
      setMode,
      toggleTheme,
      powerSave,
      setPowerSave,
      togglePowerSave,
      prefersReducedMotion,
    ],
  )

  return (
    <PreferencesContext.Provider value={value}>{children}</PreferencesContext.Provider>
  )
}

export function usePreferences() {
  const value = useContext(PreferencesContext)
  if (!value) throw new Error('usePreferences must be used inside PreferencesProvider')
  return value
}
