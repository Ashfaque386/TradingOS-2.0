'use client'

import { type ReactNode, createContext, use, useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { type OperatingValue, type OperatingValueValue, getOperatingValues, restoreOperatingValue, setOperatingValue } from '@/lib/api'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

// The values every Settings page shows its share of, read once for all of them: the find box looks
// through the lot, and a page keeps its numbers while another one is open.

type Saved = { key: string; undo: () => Promise<void> }

type SettingsValues = {
  values: OperatingValue[] | null
  error: string | null
  refresh: () => Promise<void>
  canEdit: boolean
  /** Saves a value, or with `restore` puts back the one the app ships with. Throws when refused. */
  save: (entry: OperatingValue, value: OperatingValueValue) => Promise<void>
  restore: (entry: OperatingValue) => Promise<void>
  /** The change just made, and how to take it back. */
  saved: Saved | null
}

const Context = createContext<SettingsValues | null>(null)

export function SettingsValuesProvider({ children }: { children: ReactNode }) {
  const { role } = useAuth()
  const { data, error, refresh } = usePolling(getOperatingValues, { intervalMs: 300_000 })
  const [saved, setSaved] = useState<Saved | null>(null)

  const putBack = async (entry: OperatingValue) => {
    await (entry.overridden ? setOperatingValue(entry.key, entry.value) : restoreOperatingValue(entry.key))
    setSaved(null)
    await refresh()
  }
  const change = async (entry: OperatingValue, work: () => Promise<unknown>) => {
    await work()
    await refresh()
    setSaved({ key: entry.key, undo: () => putBack(entry) })
  }

  return (
    <Context
      value={{
        values: data?.values ?? null,
        error,
        refresh,
        canEdit: can(role, 'PUT /api/v1/settings/operating-values/{key}'),
        save: (entry, value) => change(entry, () => setOperatingValue(entry.key, value)),
        restore: (entry) => change(entry, () => restoreOperatingValue(entry.key)),
        saved,
      }}
    >
      {children}
    </Context>
  )
}

export function useSettingsValues(): SettingsValues {
  const values = use(Context)
  if (!values) throw new Error('useSettingsValues belongs inside SettingsValuesProvider')
  return values
}
