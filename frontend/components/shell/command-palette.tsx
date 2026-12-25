'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { BatteryMedium, Bot, ChartCandlestick, Palette, Search, ShieldCheck, SlidersHorizontal } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { usePreferences } from '@/components/shell/preferences-provider'
import { SECTION_ICONS } from '@/components/shell/section-icons'
import { getAgents, getFoUniverse, isAuthenticated } from '@/lib/api'
import { navFor, sectionLabel } from '@/lib/nav'
import { SECTION_IDS, SECTION_WORDS, sectionToUrl } from '@/lib/settings-view'
import { THEME_CHOICES } from '@/lib/theme'
import { useFocusTrap } from '@/lib/use-focus-trap'

const OPEN_EVENT = 'tradingos:open-command-palette'

export function openCommandPalette() {
  window.dispatchEvent(new Event(OPEN_EVENT))
}

type Command = {
  id: string
  label: string
  /** What kind of thing it is, or where it leads. */
  hint: string
  group: 'Pages' | 'Settings' | 'Stocks' | 'Agents' | 'Actions' | 'Themes'
  icon: React.ComponentType<{ className?: string }>
  keywords?: string
  run: () => void
}

/** How many of a group to list: 224 stock names are searched, not scrolled through. */
const GROUP_LIMIT = 8

export function CommandPalette() {
  const router = useRouter()
  const { powerSave, togglePowerSave, choice, setChoice } = usePreferences()
  const { role } = useAuth()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [activeIndex, setActiveIndex] = useState(0)
  const [agents, setAgents] = useState<{ id: string; name: string; department: string }[]>([])
  const [stocks, setStocks] = useState<{ symbol: string; sector: string | null }[]>([])
  const inputRef = useRef<HTMLInputElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)

  const close = useCallback(() => {
    setOpen(false)
    setQuery('')
    setActiveIndex(0)
  }, [])

  useFocusTrap(panelRef, close, open)

  const go = useCallback(
    (href: string) => {
      router.push(href)
      close()
    },
    [router, close],
  )

  const commands = useMemo<Command[]>(() => {
    const pages: Command[] = navFor(role).map((target) => {
      const section = sectionLabel(target.section)
      return {
        id: `page-${target.href}`,
        label: target.label,
        hint: section === target.label ? 'Page' : section,
        group: 'Pages',
        icon: SECTION_ICONS[target.section],
        keywords: target.keywords,
        run: () => go(target.href),
      }
    })
    const settings: Command[] = SECTION_IDS.map((id) => ({
      id: `settings-${id}`,
      label: SECTION_WORDS[id].label,
      hint: 'Settings',
      group: 'Settings',
      icon: SlidersHorizontal,
      keywords: SECTION_WORDS[id].keywords,
      run: () => go(sectionToUrl(id)),
    }))
    const stockCommands: Command[] = stocks.map((stock) => ({
      id: `stock-${stock.symbol}`,
      label: stock.symbol,
      hint: stock.sector ?? 'Stock',
      group: 'Stocks',
      icon: ChartCandlestick,
      keywords: 'stock chart',
      run: () => go(`/markets/stock?symbol=${encodeURIComponent(stock.symbol)}`),
    }))
    const agentCommands: Command[] = agents.map((agent) => ({
      id: `agent-${agent.name}`,
      label: agent.name,
      hint: `${agent.department} agent`,
      group: 'Agents',
      icon: Bot,
      run: () => go(`/agents?agent=${encodeURIComponent(agent.id)}`),
    }))
    const actions: Command[] = [
      {
        id: 'action-signoff',
        label: 'See what is waiting for a sign-off',
        hint: 'System',
        group: 'Actions',
        icon: ShieldCheck,
        keywords: 'approve review queue view sign-off',
        run: () => go('/system/go-live'),
      },
      {
        id: 'action-power-save',
        label: powerSave ? 'Turn animations back on' : 'Use fewer animations',
        hint: powerSave ? 'Off now' : 'On now',
        group: 'Actions',
        icon: BatteryMedium,
        keywords: 'power save battery motion performance',
        run: () => {
          togglePowerSave()
          close()
        },
      },
    ]
    const themes: Command[] = THEME_CHOICES.map((option) => ({
      id: `theme-${option.id}`,
      label: option.id === 'system' ? 'Theme: follow system' : `Theme: ${option.label}`,
      hint: choice === option.id ? 'Showing' : 'Switch to it',
      group: 'Themes',
      icon: Palette,
      keywords: 'theme colour color palette dark light appearance',
      run: () => {
        setChoice(option.id)
        close()
      },
    }))
    return [...pages, ...settings, ...stockCommands, ...agentCommands, ...actions, ...themes]
  }, [role, stocks, agents, powerSave, choice, go, togglePowerSave, setChoice, close])

  const grouped = useMemo(() => {
    const q = query.trim().toLowerCase()
    const map = new Map<Command['group'], Command[]>()
    for (const command of commands) {
      // With nothing typed: pages, actions and themes. Stocks, agents and settings are long lists,
      // looked up by name.
      if (!q && !['Pages', 'Actions', 'Themes'].includes(command.group)) continue
      if (q && !`${command.label} ${command.hint} ${command.keywords ?? ''}`.toLowerCase().includes(q)) continue
      map.set(command.group, [...(map.get(command.group) ?? []), command])
    }
    // A name that starts with what was typed comes before one that only mentions it.
    const starts = (command: Command) => (q && command.label.toLowerCase().startsWith(q) ? 0 : 1)
    return [...map.entries()]
      .map(([group, items]) => [group, [...items].sort((a, b) => starts(a) - starts(b)).slice(0, q ? GROUP_LIMIT : items.length)] as const)
      .sort(([, a], [, b]) => starts(a[0]) - starts(b[0]))
  }, [commands, query])
  const shown = useMemo(() => grouped.flatMap(([, items]) => items), [grouped])

  // Ctrl+K (or ⌘K) from anywhere, and the search button in the top bar.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setOpen((current) => !current)
      }
      if (event.key === 'Escape') close()
    }
    const onOpen = () => setOpen(true)
    window.addEventListener('keydown', onKeyDown)
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.removeEventListener(OPEN_EVENT, onOpen)
    }
  }, [close])

  useEffect(() => {
    if (open) {
      const timer = window.setTimeout(() => inputRef.current?.focus(), 10)
      return () => window.clearTimeout(timer)
    }
  }, [open])

  // Read on open, not on mount: the box is mounted everywhere, sign-in included, where there is nobody
  // to ask for yet. A list that cannot be read is left out; the pages are always there.
  useEffect(() => {
    if (!open || !isAuthenticated()) return
    let cancelled = false
    void Promise.allSettled([getAgents(), getFoUniverse()]).then(([agentsRead, universe]) => {
      if (cancelled) return
      if (agentsRead.status === 'fulfilled') {
        setAgents(agentsRead.value.map((agent) => ({ id: agent.agent_id, name: agent.display_name, department: agent.department })))
      }
      if (universe.status === 'fulfilled') {
        setStocks(universe.value.underlyings.map((u) => ({ symbol: u.symbol, sector: u.sector })))
      }
    })
    return () => {
      cancelled = true
    }
  }, [open])

  if (!open) return null

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      setActiveIndex((index) => Math.min(index + 1, shown.length - 1))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setActiveIndex((index) => Math.max(index - 1, 0))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      shown[activeIndex]?.run()
    }
  }

  return (
    <div className="veil veil-top" role="button" tabIndex={-1} aria-label="Close search" onClick={close}>
      <div
        ref={panelRef}
        tabIndex={-1}
        className="search-panel"
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="search-field">
          <Search aria-hidden="true" />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              setActiveIndex(0) // a new query starts at its first result
            }}
            onKeyDown={onKeyDown}
            placeholder="Search pages, stocks, agents and settings"
            aria-label="Search pages, stocks, agents and settings"
          />
          <kbd>Esc</kbd>
        </div>

        <div className="search-results">
          {shown.length === 0 && <p className="search-empty">Nothing matches &ldquo;{query}&rdquo;.</p>}
          {grouped.map(([group, items]) => (
            <div key={group} className="search-group">
              <p>{group}</p>
              {items.map((command) => {
                const index = shown.indexOf(command)
                const Icon = command.icon
                return (
                  <button
                    key={command.id}
                    type="button"
                    className="search-result"
                    data-active={index === activeIndex || undefined}
                    onMouseEnter={() => setActiveIndex(index)}
                    onClick={command.run}
                  >
                    <Icon aria-hidden="true" />
                    <span>{command.label}</span>
                    <small>{command.hint}</small>
                  </button>
                )
              })}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
