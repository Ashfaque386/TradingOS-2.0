'use client'

import { type ReactNode, useState } from 'react'
import { Panel } from '@/components/ui/panel'
import { useSettingsValues } from '@/features/settings/settings-values'
import { ValueRow } from '@/features/settings/value-row'
import { many } from '@/lib/format'
import { valuesOn } from '@/lib/operating-values'
import type { SettingsPage } from '@/lib/settings-view'

/** A page's settings: a panel for each heading, then the rarely changed ones, folded away. `after` puts
 * a line under a heading's rows. */
export function ValuePanels({ page, after = {} }: { page: SettingsPage; after?: Record<string, ReactNode> }) {
  const { values } = useSettingsValues()
  const [open, setOpen] = useState(false)
  if (!values) return null // the frame says why, or that it is reading them
  const { sections, advanced } = valuesOn(values, page)
  const moved = advanced.filter((entry) => entry.overridden && entry.value !== entry.default).length

  return (
    <>
      {sections.map((section) => (
        <Panel key={section.heading} title={section.heading}>
          <ul className="set-rows">
            {section.values.map((entry) => <ValueRow key={entry.key} entry={entry} />)}
          </ul>
          {after[section.heading] && <p className="note set-after">{after[section.heading]}</p>}
        </Panel>
      ))}
      {advanced.length > 0 && (
        <Panel
          title="Advanced"
          note={`${many(advanced.length, 'setting')} you will rarely need.${moved > 0 ? ` You changed ${moved}.` : ''}`}
          className={open ? undefined : 'panel-shut'}
          actions={<button type="button" className="btn" aria-expanded={open} aria-label={open ? 'Hide the advanced settings' : 'Show the advanced settings'} onClick={() => setOpen((is) => !is)}>{open ? 'Hide' : 'Show'}</button>}
        >
          {open && (
            <ul className="set-rows">
              {advanced.map((entry) => <ValueRow key={entry.key} entry={entry} />)}
            </ul>
          )}
        </Panel>
      )}
    </>
  )
}
