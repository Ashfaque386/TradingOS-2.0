'use client'

import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useSyncExternalStore } from 'react'
import { writeSetting } from '@/lib/safe-storage'
import { useHydrated, useMediaQuery } from '@/lib/use-media-query'
import {
  DARK_THEME_KEY,
  DEFAULT_DARK_THEME,
  DEFAULT_MODE,
  MENU_KEY,
  MODE_KEY,
  SYSTEM_LIGHT_QUERY,
  choiceOf,
  pick,
  storedTheme,
  themeFor,
  type StoredTheme,
  type Theme,
  type ThemeChoice,
} from '@/lib/theme'

type PreferencesContextValue = {
  /** The theme showing (Follow system already worked out). */
  theme: Theme
  /** What was picked: a theme, or Follow system. */
  choice: ThemeChoice
  setChoice: (choice: ThemeChoice) => void
  /** The sidebar shows icons only. */
  menuFolded: boolean
  toggleMenu: () => void
  /** Fewer animations, by choice. */
  powerSave: boolean
  setPowerSave: (enabled: boolean) => void
  togglePowerSave: () => void
  prefersReducedMotion: boolean
  /** True when either the choice above or the operating system's reduced-motion setting is on. */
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

type Saved = { theme: StoredTheme; powerSave: boolean; menuFolded: boolean }

function savedSnapshot(): string {
  const saved: Saved = {
    theme: storedTheme(readSaved),
    powerSave: readSaved(POWER_SAVE_KEY) === 'true',
    menuFolded: readSaved(MENU_KEY) === 'true',
  }
  return JSON.stringify(saved)
}

const SAVED_ON_SERVER = JSON.stringify({
  theme: { mode: DEFAULT_MODE, dark: DEFAULT_DARK_THEME },
  powerSave: false,
  menuFolded: false,
} satisfies Saved)

export function PreferencesProvider({ children }: { children: React.ReactNode }) {
  const savedText = useSyncExternalStore(subscribeSaved, savedSnapshot, () => SAVED_ON_SERVER)
  const { theme: stored, powerSave, menuFolded } = useMemo(() => JSON.parse(savedText) as Saved, [savedText])
  // False while hydrating (the server's defaults are showing): until then <html> keeps what the
  // <head> script set (lib/theme.ts), so hydration never repaints a light page dark for a moment.
  const hydrated = useHydrated()
  // With Follow system the theme goes with the operating system's setting as it changes.
  const systemLight = useMediaQuery(SYSTEM_LIGHT_QUERY)
  const prefersReducedMotion = useMediaQuery(REDUCED_MOTION_QUERY)
  const theme = themeFor(stored, systemLight)
  const choice = choiceOf(stored)

  // Put the choices on <html>, so the styles and every route (sign-in too) follow them.
  useLayoutEffect(() => {
    const root = document.documentElement
    if (!hydrated) return
    root.setAttribute('data-theme', theme)
    root.setAttribute('data-theme-mode', stored.mode)
    root.setAttribute('data-menu', menuFolded ? 'folded' : 'open')
    root.setAttribute('data-power-save', String(powerSave))
    root.setAttribute('data-reduced-motion', String(prefersReducedMotion))
  }, [hydrated, theme, stored.mode, menuFolded, powerSave, prefersReducedMotion])

  const setChoice = useCallback(
    (next: ThemeChoice) => {
      const saved = pick(next, stored)
      save(MODE_KEY, saved.mode)
      save(DARK_THEME_KEY, saved.dark)
      announce()
    },
    [stored],
  )

  const toggleMenu = useCallback(() => {
    save(MENU_KEY, readSaved(MENU_KEY) !== 'true')
    announce()
  }, [])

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
      theme,
      choice,
      setChoice,
      menuFolded,
      toggleMenu,
      powerSave,
      setPowerSave,
      togglePowerSave,
      prefersReducedMotion,
      reduceMotion: powerSave || prefersReducedMotion,
    }),
    [theme, choice, setChoice, menuFolded, toggleMenu, powerSave, setPowerSave, togglePowerSave, prefersReducedMotion],
  )

  return <PreferencesContext.Provider value={value}>{children}</PreferencesContext.Provider>
}

export function usePreferences() {
  const value = useContext(PreferencesContext)
  if (!value) throw new Error('usePreferences must be used inside PreferencesProvider')
  return value
}
