'use client'

import { type ReactNode, useId, useState } from 'react'
import Link from 'next/link'
import { usePathname, useRouter } from 'next/navigation'
import { Search } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel } from '@/components/ui/panel'
import { SettingsValuesProvider, useSettingsValues } from '@/features/settings/settings-values'
import { ValueRow } from '@/features/settings/value-row'
import { valuesMatching } from '@/lib/operating-values'
import { PAGE_IDS, SETTINGS_MENU, SETTINGS_PAGES, type SettingsPage, isSettingsPage, pageAt, pagesMatching, settingsHref } from '@/lib/settings-view'

// The frame round every Settings page: its name, the menu of pages (a list to pick from on a phone) and
// the box that finds a setting whichever page it is on.

/** The pages that have values of their own, and so a word on how they save. */
const HOW_IT_SAVES = 'A switch or a choice saves at once; a number when you press Enter. A dot marks what you have changed.'

export function SettingsFrame({ children }: { children: ReactNode }) {
  return (
    <SettingsValuesProvider>
      <Frame>{children}</Frame>
    </SettingsValuesProvider>
  )
}

function Frame({ children }: { children: ReactNode }) {
  const page = pageAt(usePathname())
  const router = useRouter()
  const { values, error, refresh, canEdit } = useSettingsValues()
  const [text, setText] = useState('')
  const finding = text.trim() !== ''
  const pickId = useId()
  const hasValues = values?.some((entry) => entry.page === page) ?? false

  return (
    <>
      <PageHeader title={finding ? 'Settings' : SETTINGS_PAGES[page].label}>
        {!finding && page === 'trading-desk' && HOW_IT_SAVES}
      </PageHeader>
      <div className="set-frame">
        <div className="set-side">
          <label className="find">
            <Search aria-hidden="true" />
            <input value={text} onChange={(event) => setText(event.target.value)} placeholder="Find a setting" aria-label="Find a setting" type="search" />
          </label>
          <nav className="set-menu" aria-label="Settings pages">
            {SETTINGS_MENU.map((group) => (
              <div key={group.group ?? 'more'}>
                {group.group && <p>{group.group}</p>}
                <ul>
                  {group.pages.map((id) => (
                    <li key={id}>
                      <Link href={settingsHref(id)} aria-current={!finding && id === page ? 'page' : undefined} onClick={() => setText('')}>
                        {SETTINGS_PAGES[id].label}
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </nav>
          <div className="set-pick">
            <label htmlFor={pickId}>Settings page</label>
            <select
              id={pickId}
              className="field-box"
              value={page}
              onChange={(event) => {
                setText('')
                if (isSettingsPage(event.target.value)) router.push(settingsHref(event.target.value))
              }}
            >
              {PAGE_IDS.map((id) => <option key={id} value={id}>{SETTINGS_PAGES[id].label}</option>)}
            </select>
          </div>
        </div>

        <div className="view set-body">
          {error && !values && <ErrorNotice message={`Could not read the settings: ${error}`} onRetry={() => void refresh()} />}
          {finding ? (
            <Found text={text} onOpen={() => setText('')} />
          ) : (
            <>
              {!canEdit && hasValues && <p className="note">Only an administrator can change what is set here.</p>}
              {children}
            </>
          )}
        </div>
      </div>
    </>
  )
}

/** What the find box turned up: the pages by name, then the settings themselves, ready to change. */
function Found({ text, onOpen }: { text: string; onOpen: () => void }) {
  const { values } = useSettingsValues()
  const pages = pagesMatching(text)
  const settings = valuesMatching(values ?? [], text)
  const label = (page: string) => SETTINGS_PAGES[page as SettingsPage]?.label ?? page
  return (
    <Panel title={<>Results for &ldquo;{text.trim()}&rdquo;</>}>
      {pages.length + settings.length === 0 ? (
        <Empty role="status">Nothing matches. Try &ldquo;stop&rdquo;, &ldquo;holiday&rdquo; or &ldquo;backup&rdquo;.</Empty>
      ) : (
        <ul className="set-rows">
          {pages.map((id) => (
            <li key={id} className="set-row">
              <div className="set-row-text"><b>{SETTINGS_PAGES[id].label}</b></div>
              <div className="set-row-control">
                <Link className="btn" href={settingsHref(id)} onClick={onOpen} aria-label={`Open ${SETTINGS_PAGES[id].label}`}>Open</Link>
              </div>
            </li>
          ))}
          {settings.map((entry) => <ValueRow key={entry.key} entry={entry} where={`${label(entry.page)}, ${entry.heading}`} />)}
        </ul>
      )}
    </Panel>
  )
}
