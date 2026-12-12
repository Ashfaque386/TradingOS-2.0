'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import {
  BellRing,
  Search,
  Command,
  Circle,
  Clock,
  Palette,
  Moon,
  Sun,
  Battery,
  ChevronDown,
} from 'lucide-react'
import { roleLabel } from '@/components/auth/auth-provider'
import type { Role } from '@/lib/api'
import { PALETTES, usePreferences } from '@/components/providers/preferences-provider'
import { THEME_MODES, isLightPalette, modeLabel } from '@/lib/theme'
import { OPEN_COMMAND_PALETTE_EVENT } from '@/components/shell/command-palette'
import { chipLabel } from '@/lib/engine-alerts'

function openCommandPalette() {
  window.dispatchEvent(new Event(OPEN_COMMAND_PALETTE_EVENT))
}

interface TopBarProps {
  palette?: string
  onPaletteChange?: (palette: string) => void
  powerSave?: boolean
  onPowerSaveChange?: (enabled: boolean) => void
  /** `checking` is the first read still in flight; `unknown` is a read that failed. */
  marketHours?: 'open' | 'closed' | 'unknown' | 'checking'
  systemHealth?: 'healthy' | 'degraded' | 'critical' | 'checking'
  /** Open engine alerts; null when they could not be read (then nothing is shown, not a zero). */
  engineAlerts?: { open: number; critical: number } | null
  userName?: string
  onUserMenu?: () => void
  role?: Role
  onLogout?: () => void
}

export function TopBar({
  palette = 'nominal',
  onPaletteChange,
  powerSave = false,
  onPowerSaveChange,
  marketHours = 'open',
  systemHealth = 'healthy',
  engineAlerts = null,
  userName = 'User',
  onUserMenu,
  role = 'ReadOnlyAuditor',
  onLogout,
}: TopBarProps) {
  const router = useRouter()
  const { mode, setMode, toggleTheme } = usePreferences()
  const lightShowing = isLightPalette(palette)
  const [showPaletteMenu, setShowPaletteMenu] = useState(false)
  const [showUserMenu, setShowUserMenu] = useState(false)

  const healthColor = {
    healthy: '#10b981',
    degraded: '#f59e0b',
    critical: '#ef4444',
    checking: '#64748b',
  }[systemHealth]

  const currentPalette = PALETTES.find((p) => p.id === palette)
  const alertsChip = engineAlerts ? chipLabel(engineAlerts.open, engineAlerts.critical) : null

  return (
    <header className="shell-topbar fixed top-0 left-0 right-0 h-16 border-b border-[var(--glass-border)] flex items-center justify-between px-2 sm:px-6 z-40">
      {/* Left: Logo/Brand */}
      <div className="flex shrink-0 items-center gap-3">
        <div className="w-8 h-8 rounded-lg bg-[var(--current-accent)]/20 border border-[var(--current-accent)]/50 flex items-center justify-center">
          <Zap className="w-4 h-4 text-[var(--current-accent)]" />
        </div>
        <span className="font-mono text-sm font-bold text-foreground hidden sm:inline">
          TradingOS 2.0
        </span>
      </div>

      {/* Center: Search/Command */}
      <div className="flex-1 min-w-0 max-w-md mx-1.5 sm:mx-6">
        <button
          onClick={openCommandPalette}
          aria-label="Open command palette"
          className="w-full flex items-center justify-center sm:justify-start gap-2 px-2 sm:px-3 py-2 rounded-lg bg-white/5 border border-[var(--glass-border)] text-muted-foreground hover:text-foreground hover:bg-white/10 transition-all duration-200"
        >
          <Search className="w-4 h-4" />
          <span className="text-sm text-muted-foreground hidden sm:inline">
            Search or press
          </span>
          <kbd className="hidden sm:inline ml-auto px-1.5 py-0.5 text-xs bg-white/10 rounded border border-white/20">
            ⌘K
          </kbd>
        </button>
      </div>

      {/* Right: Controls (tighter below sm, so a 390 px phone shows every control) */}
      <div className="flex shrink-0 items-center gap-1 sm:gap-3">
        {/* Health indicator */}
        <div
          className="flex items-center gap-2 px-1.5 sm:px-2.5 py-1.5 rounded-lg bg-white/5 border border-[var(--glass-border)] text-xs font-medium text-muted-foreground"
          title={`System health: ${systemHealth}`}
        >
          <Circle
            className="w-2 h-2 fill-current"
            style={{ color: healthColor }}
          />
          <span className="hidden sm:inline capitalize">{systemHealth}</span>
        </div>

        {/* Open engine alerts: links to the panel on the paper desk */}
        {alertsChip && engineAlerts && (
          <Link
            href="/paper-trading#engine-alerts"
            title={alertsChip.title}
            aria-label={alertsChip.title}
            data-testid="engine-alerts-chip"
            className={`flex items-center gap-1.5 px-1.5 sm:px-2.5 py-1.5 rounded-lg border text-xs font-medium transition-all duration-200 ${
              engineAlerts.critical > 0
                ? 'border-rose-400/40 bg-rose-400/10 text-rose-200 hover:bg-rose-400/20'
                : 'border-amber-400/40 bg-amber-400/10 text-amber-200 hover:bg-amber-400/20'
            }`}
          >
            <BellRing className="w-4 h-4" aria-hidden="true" />
            <span className="hidden sm:inline">{alertsChip.text}</span>
            <span className="sm:hidden">{engineAlerts.open}</span>
          </Link>
        )}

        {/* Market hours */}
        <div
          className="flex items-center gap-1.5 px-1.5 sm:px-2.5 py-1.5 rounded-lg bg-white/5 border border-[var(--glass-border)] text-xs font-mono text-muted-foreground"
          title="Market hours (NSE/BSE IST)"
        >
          <Clock className="w-4 h-4" />
          <span className="hidden sm:inline uppercase">
            {marketHours === 'open' ? 'OPEN' : marketHours === 'closed' ? 'CLOSED' : marketHours === 'checking' ? '…' : 'UNKNOWN'}
          </span>
        </div>

        {/* Light/dark switch (P4): one click to the other mode; the palette menu also offers Follow system */}
        <button
          type="button"
          onClick={toggleTheme}
          data-testid="theme-toggle"
          aria-label={lightShowing ? 'Switch to dark mode' : 'Switch to light mode'}
          title={lightShowing ? 'Switch to dark mode' : 'Switch to light mode'}
          className="flex items-center gap-1.5 px-1.5 sm:px-2.5 py-1.5 rounded-lg bg-white/5 border border-[var(--glass-border)] text-muted-foreground hover:text-foreground transition-all duration-200"
        >
          {lightShowing ? <Moon className="w-4 h-4" aria-hidden="true" /> : <Sun className="w-4 h-4" aria-hidden="true" />}
        </button>

        {/* Palette switcher */}
        <div className="relative">
          <button
            onClick={() => setShowPaletteMenu(!showPaletteMenu)}
            aria-label="Switch palette"
            aria-expanded={showPaletteMenu}
            className="flex items-center gap-1.5 px-1.5 sm:px-2.5 py-1.5 rounded-lg bg-white/5 border border-[var(--glass-border)] text-muted-foreground hover:text-foreground transition-all duration-200"
            title="Switch palette"
          >
            <Palette className="w-4 h-4" />
            <span className="hidden sm:inline text-xs font-medium capitalize">
              {currentPalette?.label}
            </span>
            <ChevronDown className="w-3 h-3" />
          </button>

          {showPaletteMenu && (
            <div className="absolute right-0 mt-2 w-44 bg-[var(--glass-bg)] border border-[var(--glass-border)] rounded-lg shadow-xl z-50">
              <div role="group" aria-label="Mode" className="flex border-b border-[var(--glass-border)]" data-testid="theme-modes">
                {THEME_MODES.map((m) => (
                  <button
                    key={m}
                    type="button"
                    aria-pressed={mode === m}
                    onClick={() => {
                      setMode(m)
                      setShowPaletteMenu(false)
                    }}
                    className={`flex-1 px-1 py-2 text-xs font-medium transition-all duration-200 ${
                      mode === m ? 'bg-white/10 text-foreground' : 'text-muted-foreground hover:bg-white/5'
                    }`}
                  >
                    {m === 'system' ? 'System' : modeLabel(m)}
                  </button>
                ))}
              </div>
              {PALETTES.map((p) => (
                <button
                  key={p.id}
                  onClick={() => {
                    onPaletteChange?.(p.id)
                    setShowPaletteMenu(false)
                  }}
                  className={`w-full flex items-center gap-2 px-3 py-2 text-sm transition-all duration-200 ${
                    palette === p.id
                      ? 'bg-white/10 text-foreground'
                      : 'text-muted-foreground hover:bg-white/5'
                  }`}
                >
                  <div
                    className="w-3 h-3 rounded-full border border-white/20"
                    style={{ backgroundColor: p.color }}
                  />
                  {p.label}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Power save toggle */}
        <button
          onClick={() => onPowerSaveChange?.(!powerSave)}
          className={`flex items-center gap-1.5 px-1.5 sm:px-2.5 py-1.5 rounded-lg border transition-all duration-200 ${
            powerSave
              ? 'bg-[var(--current-accent)]/20 border-[var(--current-accent)]/50 text-[var(--current-accent)]'
              : 'bg-white/5 border-[var(--glass-border)] text-muted-foreground hover:text-foreground'
          }`}
          title="Power save mode"
        >
          <Battery className="w-4 h-4" />
        </button>

        {/* User menu */}
        <div className="relative">
          <button
            onClick={() => setShowUserMenu(!showUserMenu)}
            aria-label={userName}
            aria-expanded={showUserMenu}
            className="flex items-center gap-1 sm:gap-2 px-1.5 sm:px-3 py-1.5 rounded-lg bg-white/5 border border-[var(--glass-border)] text-muted-foreground hover:text-foreground transition-all duration-200"
          >
            <div className="w-6 h-6 rounded-full bg-[var(--current-accent)]/20 border border-[var(--current-accent)]/50" />
            <span className="text-sm font-medium hidden sm:inline">{userName}</span>
            <ChevronDown className="w-3 h-3" />
          </button>

          {showUserMenu && (
            <div className="absolute right-0 mt-2 w-48 bg-[var(--glass-bg)] border border-[var(--glass-border)] rounded-lg shadow-xl z-50">
              <div className="px-3 py-2 border-b border-[var(--glass-border)] text-xs text-muted-foreground">
                <span className="block">{userName}</span>
                <span className="mt-1 block font-mono text-[9px] uppercase tracking-wider text-cyan-300/70">{roleLabel(role)}</span>
              </div>
              <button
                onClick={() => {
                  setShowUserMenu(false)
                  router.push('/settings')
                }}
                className="w-full text-left px-3 py-2 text-sm text-muted-foreground hover:text-foreground hover:bg-white/5 transition-all duration-200"
              >
                Settings
              </button>
              <button onClick={onLogout} className="w-full text-left px-3 py-2 text-sm text-destructive hover:bg-white/5 transition-all duration-200 border-t border-[var(--glass-border)]">
                Logout
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  )
}

function Zap({ className }: { className: string }) {
  return (
    <svg
      className={className}
      fill="currentColor"
      viewBox="0 0 24 24"
    >
      <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z" />
    </svg>
  )
}
