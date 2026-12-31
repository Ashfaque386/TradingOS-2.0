'use client'

import { useEffect, useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { type TradeMode, getOrchestratorReports } from '@/lib/api'
import { usePolling } from '@/lib/use-polling'
import { RefusedList } from './refused-setups'

const MODES = [{ id: 'paper', label: 'Paper' }, { id: 'live', label: 'Live' }] as const

/** What the desk wrote after each session and each week, newest first, the newest one open. */
export function DeskNotes() {
  const [mode, setMode] = useState<TradeMode>('paper')
  const notes = usePolling(() => getOrchestratorReports(undefined, 20, mode), { intervalMs: 120_000 })
  const refresh = notes.refresh
  useEffect(() => {
    void refresh()
  }, [mode, refresh])
  const shown = notes.data?.filter((n) => n.mode === mode) ?? null
  return (
    <Panel
      title="The desk’s own notes"
      note="Written after each session (3:45 PM) and each Saturday morning, and sent to the channels that ask for reports."
      actions={<Segments calm label="Paper or live" value={mode} options={MODES} onChange={setMode} />}
    >
      {notes.error && <ErrorNotice message={`The notes are not loading: ${notes.error}`} onRetry={() => void notes.refresh()} />}
      {!shown ? !notes.error && <Empty role="status">Loading the notes…</Empty> : shown.length === 0 ? (
        <Empty>No note yet: the first comes after the next session.</Empty>
      ) : (
        <ScrollBox label="The desk’s notes" tall>
          <ul className="notes">
            {shown.map((n, i) => (
              <li key={n.id}>
                <details open={i === 0}>
                  <summary>{n.title}</summary>
                  {n.body.split('\n').filter((line) => line.trim()).map((line, j) => <p key={j}>{line}</p>)}
                  {n.numbers.refused && <RefusedList refused={n.numbers.refused} />}
                </details>
              </li>
            ))}
          </ul>
        </ScrollBox>
      )}
    </Panel>
  )
}
