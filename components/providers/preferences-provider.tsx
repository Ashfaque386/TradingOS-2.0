'use client'

import {
  createContext,
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useSyncExternalStore,
} from 'react'
import { writeSetting } from '@/lib/safe-storage'
import { useHydrated, useMediaQuery } from '@/lib/use-media-query'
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

// The saved choices: read from localStorage, and also kept here, so a choice applies for this visit
// even where storage refuses it. Components read them through useSyncExternalStore.
const POWER_SAVE_KEY = 'tradingos-power-save'
const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)'
const remembered = new Map<string, string>()
const listeners = new Set<() => void>()

function readSaved(key: string): string | null {
  return remembered.has(key) ? (remembered.get(key) ?? null) : readStorage(key)
}

function save(key: string, value: string | boolean) {
  remembered.set(key, String(value))
  writeSetting(key, value)
}

function announce() {
  for (const listener of listeners) listener()
}

function subscribeSaved(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

type Saved = { theme: StoredTheme; powerSave: boolean }

function savedSnapshot(): string {
  const saved: Saved = { theme: storedTheme(readSaved), powerSave: readSaved(POWER_SAVE_KEY) === 'true' }
  return JSON.stringify(saved)
}

const SAVED_ON_SERVER = JSON.stringify({ theme: { mode: DEFAULT_MODE, dark: DEFAULT_DARK_PALETTE }, powerSave: false } satisfies Saved)

export function PreferencesProvider({ children }: { children: React.ReactNode }) {
  const savedText = useSyncExternalStore(subscribeSaved, savedSnapshot, () => SAVED_ON_SERVER)
  const { theme, powerSave } = useMemo(() => JSON.parse(savedText) as Saved, [savedText])
  // False while hydrating (the server's defaults are showing): until then <html> keeps what the
  // <head> script set (lib/theme.ts), so hydration never repaints a light page dark for a moment.
  const themeRead = useHydrated()
  // In `system` mode the palette follows the OS setting as it changes.
  const systemLight = useMediaQuery(SYSTEM_LIGHT_QUERY)
  // The OS-level reduced-motion preference, independent of the manual toggle.
  const prefersReducedMotion = useMediaQuery(REDUCED_MOTION_QUERY)
  const palette = paletteFor(theme.mode, theme.dark, systemLight)

  // Reflect preferences onto <html> so global CSS and every route (including auth) respond.
  useLayoutEffect(() => {
    const root = document.documentElement
    if (!themeRead) return
    root.setAttribute('data-palette', palette)
    root.setAttribute('data-theme-mode', theme.mode)
    root.style.setProperty('--current-accent', ACCENTS[palette] ?? ACCENTS.nominal)
    root.setAttribute('data-power-save', String(powerSave))
    root.setAttribute('data-reduced-motion', String(prefersReducedMotion))
  }, [themeRead, palette, theme.mode, powerSave, prefersReducedMotion])

  const saveTheme = useCallback((next: StoredTheme) => {
    save(MODE_KEY, next.mode)
    save(DARK_PALETTE_KEY, next.dark)
    // What an older build reads: the palette this choice shows with the OS as it is now.
    let systemPrefersLight = false
    try {
      systemPrefersLight = window.matchMedia(SYSTEM_LIGHT_QUERY).matches
    } catch {
      systemPrefersLight = false
    }
    save(PALETTE_KEY, paletteFor(next.mode, next.dark, systemPrefersLight))
    announce()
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
    save(POWER_SAVE_KEY, enabled)
    announce()
  }, [])

  const togglePowerSave = useCallback(() => {
    save(POWER_SAVE_KEY, readSaved(POWER_SAVE_KEY) !== 'true')
    announce()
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
