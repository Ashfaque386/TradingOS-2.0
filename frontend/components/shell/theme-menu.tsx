'use client'

import Link from 'next/link'
import { Palette, SlidersHorizontal } from 'lucide-react'
import { usePreferences } from '@/components/shell/preferences-provider'
import { Menu } from '@/components/ui/menu'
import { Switch } from '@/components/ui/switch'
import { THEME_CHOICES } from '@/lib/theme'

/** The theme's own page, panel, accent and second accent, drawn by its block in styles/themes.css. */
export function ThemeSwatch({ theme }: { theme: string }) {
  return (
    <span className="theme-swatch" aria-hidden="true" data-theme={theme === 'system' ? undefined : theme}>
      <i /><i /><i /><i />
    </span>
  )
}

export function ThemeList({ onPick }: { onPick?: () => void }) {
  const { choice, setChoice } = usePreferences()
  return (
    <div role="group" aria-label="Theme" className="menu-list">
      {THEME_CHOICES.map((option) => (
        <button
          key={option.id}
          type="button"
          className="menu-item"
          aria-pressed={choice === option.id}
          onClick={() => {
            setChoice(option.id)
            onPick?.()
          }}
        >
          {option.id === 'system' ? (
            <span className="theme-swatch theme-swatch-system" aria-hidden="true">
              <i data-theme="light" /><i data-theme="midnight" />
            </span>
          ) : (
            <ThemeSwatch theme={option.id} />
          )}
          {option.label}
        </button>
      ))}
    </div>
  )
}

export function ThemeMenu() {
  const { powerSave, setPowerSave } = usePreferences()
  return (
    <Menu label="Change theme" title="Change theme" button={<Palette aria-hidden="true" />} testId="theme-menu">
      {(close) => (
        <>
          <ThemeList onPick={close} />
          <div className="menu-row">
            <span>
              Fewer animations
              <small>Saves battery</small>
            </span>
            <Switch checked={powerSave} onChange={setPowerSave} label="Fewer animations" />
          </div>
          <Link className="menu-item" href="/settings/appearance" onClick={close}>
            <SlidersHorizontal aria-hidden="true" />
            See them side by side
          </Link>
        </>
      )}
    </Menu>
  )
}
