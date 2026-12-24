'use client'

import Link from 'next/link'
import { BellRing, PanelLeft, Search } from 'lucide-react'
import { roleLabel } from '@/components/shell/auth-provider'
import { openCommandPalette } from '@/components/shell/command-palette'
import { useConsoleState } from '@/components/shell/console-state'
import { DayStrip } from '@/components/shell/day-strip'
import { usePreferences } from '@/components/shell/preferences-provider'
import { ThemeMenu } from '@/components/shell/theme-menu'
import { Menu } from '@/components/ui/menu'
import type { Role } from '@/lib/api'
import { chipLabel } from '@/lib/engine-alerts'

export function TopBar({ userName, role, onLogout }: { userName: string; role: Role; onLogout: () => void }) {
  const { menuFolded, toggleMenu } = usePreferences()
  const { engineAlerts } = useConsoleState()
  // Null when the count could not be read: then nothing is shown, not a zero.
  const chip = engineAlerts ? chipLabel(engineAlerts.open, engineAlerts.critical) : null

  return (
    <header className="top-bar">
      <button
        type="button"
        className="icon-btn top-bar-fold"
        onClick={toggleMenu}
        aria-pressed={menuFolded}
        aria-label="Fold the menu"
        title={menuFolded ? 'Show the menu' : 'Fold the menu'}
      >
        <PanelLeft aria-hidden="true" />
      </button>

      <DayStrip />

      {chip && engineAlerts && (
        <Link
          href="/system#engine-alerts"
          title={chip.title}
          aria-label={chip.title}
          data-testid="engine-alerts-chip"
          className={`alert-chip ${engineAlerts.critical > 0 ? 'alert-chip-critical' : ''}`}
        >
          <BellRing aria-hidden="true" />
          <span className="alert-chip-words">{chip.text}</span>
          <span className="alert-chip-count">{engineAlerts.open}</span>
        </Link>
      )}

      <button type="button" className="search-btn" onClick={openCommandPalette} aria-label="Search">
        <Search aria-hidden="true" />
        <span>Search</span>
        <kbd>Ctrl K</kbd>
      </button>

      <ThemeMenu />

      <Menu label={userName} title={userName} buttonClassName="avatar" button={userName.slice(0, 1).toUpperCase()}>
        {(close) => (
          <div className="menu-list">
            <p className="menu-who">
              <b>{userName}</b>
              <span>{roleLabel(role)}</span>
            </p>
            <Link href="/settings" className="menu-item" onClick={close}>Settings</Link>
            <button type="button" className="menu-item menu-item-quiet" onClick={onLogout}>Sign out</button>
          </div>
        )}
      </Menu>
    </header>
  )
}
