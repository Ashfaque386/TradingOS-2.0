'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { ArrowLeftRight, BookOpen, FlaskConical, Settings2, Sunrise, type LucideIcon } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { SECTIONS, type SectionId, navFor, sectionFor, targetFor } from '@/lib/search-index'

const SECTION_ICONS: Record<SectionId, LucideIcon> = {
  today: Sunrise,
  trades: ArrowLeftRight,
  research: FlaskConical,
  playbooks: BookOpen,
  system: Settings2,
}

// The console's navigation: five sections (Today, Trades, Research, Playbooks, System) and, under them,
// the pages of the section you are in. On a phone the sections are the bottom tab bar and the page tabs
// scroll sideways at the top. The pages come from lib/search-index.ts's NAV_TARGETS, shared with the
// command palette, so a page is offered only to a role that may use it.
export function SectionNav() {
  const pathname = usePathname()
  const { role } = useAuth()
  const pages = navFor(role)
  const current = sectionFor(pathname)
  const currentPage = targetFor(pathname)?.href
  const sectionPages = pages.filter((page) => page.section === current)

  return (
    <div className="section-nav">
      <nav className="section-bar" aria-label="Primary">
        {SECTIONS.map((section) => {
          const first = pages.find((page) => page.section === section.id)
          if (!first) return null
          const Icon = SECTION_ICONS[section.id]
          const active = section.id === current
          return (
            <Link
              key={section.id}
              href={first.href}
              className={`section-link ${active ? 'section-link-active' : ''}`}
              aria-current={active ? 'true' : undefined}
            >
              <Icon className="size-4 shrink-0" aria-hidden="true" />
              <span>{section.label}</span>
            </Link>
          )
        })}
      </nav>
      {sectionPages.length > 1 && (
        <nav className="page-tabs" aria-label="Section pages">
          {sectionPages.map((page) => {
            const active = page.href === currentPage
            return (
              <Link
                key={page.href}
                href={page.href}
                className={`page-tab ${active ? 'page-tab-active' : ''}`}
                aria-current={active ? 'page' : undefined}
              >
                {page.label}
              </Link>
            )
          })}
        </nav>
      )}
    </div>
  )
}
