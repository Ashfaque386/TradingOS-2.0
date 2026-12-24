'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { Ellipsis, LogOut, Search } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { BrandMark } from '@/components/shell/brand-mark'
import { openCommandPalette } from '@/components/shell/command-palette'
import { useConsoleState } from '@/components/shell/console-state'
import { SECTION_ICONS } from '@/components/shell/section-icons'
import { Menu } from '@/components/ui/menu'
import { PHONE_SECTIONS, SECTIONS, type SectionId, navFor, sectionFor, targetFor } from '@/lib/nav'

// The app's navigation: the sections in the sidebar (a bar along the bottom on a phone) and, above the
// page, a tab for each page of the section you are in. All of it comes from lib/nav.ts, so a page is
// offered only to a role that may use it.

/** The sections this role has a page in, each with the first of its pages. */
function useSections() {
  const pathname = usePathname()
  const { role } = useAuth()
  const pages = navFor(role)
  const current = sectionFor(pathname)
  const sections = SECTIONS.flatMap((section) => {
    const first = pages.find((page) => page.section === section.id)
    return first ? [{ ...section, href: first.href, active: section.id === current }] : []
  })
  return { sections, pages: pages.filter((page) => page.section === current), currentPage: targetFor(pathname)?.href }
}

function SectionLink({ section, className, onNavigate }: {
  section: { id: SectionId; label: string; href: string; active: boolean }
  className: string
  onNavigate?: () => void
}) {
  const { engineAlerts } = useConsoleState()
  const Icon = SECTION_ICONS[section.id]
  const waiting = section.id === 'system' && engineAlerts && engineAlerts.open > 0
  return (
    <Link
      href={section.href}
      className={className}
      title={section.label}
      aria-current={section.active ? 'true' : undefined}
      onClick={onNavigate}
    >
      <Icon aria-hidden="true" />
      <span>{section.label}</span>
      {waiting && <i className={`nav-dot ${engineAlerts.critical > 0 ? 'nav-dot-critical' : ''}`} aria-hidden="true" />}
    </Link>
  )
}

export function Sidebar() {
  const { sections } = useSections()
  return (
    <nav className="sidebar" aria-label="Main menu">
      <Link href="/" className="brand" aria-label="TradingOS, go to Today">
        <BrandMark />
        <span>TradingOS</span>
      </Link>
      {sections.filter((section) => section.id !== 'settings').map((section) => (
        <SectionLink key={section.id} section={section} className="nav-link" />
      ))}
      <span className="sidebar-gap" />
      {sections.filter((section) => section.id === 'settings').map((section) => (
        <SectionLink key={section.id} section={section} className="nav-link" />
      ))}
    </nav>
  )
}

/** The pages of the section you are in, as tabs above the page. Nothing for a section of one page. */
export function SectionTabs() {
  const { pages, currentPage } = useSections()
  if (pages.length < 2) return null
  return (
    <nav className="tabs" aria-label="Pages in this section">
      {pages.map((page) => (
        <Link key={page.href} href={page.href} className="tab" aria-current={page.href === currentPage ? 'page' : undefined}>
          {page.label}
        </Link>
      ))}
    </nav>
  )
}

export function PhoneBar({ onLogout }: { onLogout: () => void }) {
  const { sections } = useSections()
  const inBar = sections.filter((section) => PHONE_SECTIONS.includes(section.id))
  const behindMore = sections.filter((section) => !PHONE_SECTIONS.includes(section.id))
  return (
    <nav className="phone-bar" aria-label="Main menu">
      {inBar.map((section) => (
        <SectionLink key={section.id} section={section} className="phone-link" />
      ))}
      <Menu
        label="More"
        side="above"
        buttonClassName={`phone-link ${behindMore.some((section) => section.active) ? 'phone-link-active' : ''}`}
        button={<><Ellipsis aria-hidden="true" /><span>More</span></>}
      >
        {(close) => (
          <div className="menu-list">
            {behindMore.map((section) => (
              <SectionLink key={section.id} section={section} className="menu-item" onNavigate={close} />
            ))}
            <button type="button" className="menu-item" onClick={() => { close(); openCommandPalette() }}>
              <Search aria-hidden="true" /> Search
            </button>
            <button type="button" className="menu-item menu-item-quiet" onClick={onLogout}>
              <LogOut aria-hidden="true" /> Sign out
            </button>
          </div>
        )}
      </Menu>
    </nav>
  )
}
