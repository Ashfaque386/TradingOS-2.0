'use client'

import { Pause, Play, RotateCcw } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { Lane, OrchestratorDecision, OrchestratorTrade, ReplayWhatIf } from '@/lib/api'
import { getLanes, getOrchestratorDecisions, getOrchestratorTrades, replayRecordedDay } from '@/lib/api'
import { dayLong } from '@/lib/format'
import { clock12, minutesOf } from '@/lib/today'

const FROM = minutesOf('09:15')
const TO = minutesOf('15:30')

export interface Replay {
  day: string
  decisions: OrchestratorDecision[] // newest first
  trades: OrchestratorTrade[]
  lanes: Lane[]
  minute: number
  playing: boolean
}

/** Runs a recorded day through the desk again and reads back everything it did. */
export async function runReplay(day: string, whatIf: ReplayWhatIf, play: boolean): Promise<Replay> {
  const run = await replayRecordedDay(day, 10, whatIf)
  const [decisions, trades, lanes] = await Promise.all([
    getOrchestratorDecisions({ runId: run.run_id, limit: 1000 }),
    getOrchestratorTrades({ runId: run.run_id }),
    run.watching.length ? getLanes(run.watching, run.day) : Promise.resolve({ lanes: [] as Lane[] }),
  ])
  return { day: run.day, decisions, trades, lanes: lanes.lanes, minute: FROM, playing: play }
}

const digits = (text: string) => text.replace(/[^0-9]/g, '')

/** Which day to play, and what to change about it. Left empty, the desk's own settings apply. */
export function ReplayPicker({ days, busy, onPlay, onCancel }: { days: { day: string; source: string }[]; busy: boolean; onPlay: (day: string, whatIf: ReplayWhatIf) => void; onCancel: () => void }) {
  const [day, setDay] = useState(days[0]?.day ?? '')
  const [instrument, setInstrument] = useState<'' | 'cash' | 'futures' | 'options'>('')
  const [capital, setCapital] = useState('')
  const [maxLoss, setMaxLoss] = useState('')
  const [maxPosition, setMaxPosition] = useState('')

  if (!days.length) {
    return (
      <div className="panel replay-pick">
        <p className="empty">No recorded session is kept yet: the minute Screener keeps one each day it runs.</p>
        <button type="button" className="btn" onClick={onCancel}>Cancel</button>
      </div>
    )
  }
  return (
    <form
      className="panel replay-pick"
      aria-label="Replay a recorded day"
      onSubmit={(event) => {
        event.preventDefault()
        onPlay(day, {
          ...(instrument ? { instrument } : {}),
          ...(Number(capital) > 0 ? { capital: Number(capital) } : {}),
          ...(Number(maxLoss) > 0 ? { max_loss_per_trade: Number(maxLoss) } : {}),
          ...(Number(maxPosition) > 0 ? { max_position_pct: Math.min(100, Number(maxPosition)) } : {}),
        })
      }}
    >
      <p className="note">The desk trades the day again from its recorded prices. Nothing it does counts, and an empty box keeps your own setting.</p>
      <div className="fields">
        <label>
          Recorded session
          <select className="field-box" value={day} onChange={(e) => setDay(e.target.value)}>
            {days.map((d) => <option key={d.day} value={d.day}>{dayLong(d.day)} ({d.source})</option>)}
          </select>
        </label>
        <label>
          Trade with
          <select className="field-box" value={instrument} onChange={(e) => setInstrument(e.target.value as typeof instrument)}>
            <option value="">As set</option>
            <option value="cash">Shares</option>
            <option value="futures">Futures, modelled</option>
            <option value="options">Options, modelled</option>
          </select>
        </label>
        <label>Capital, ₹<input className="field-box" inputMode="numeric" placeholder="As set" value={capital} onChange={(e) => setCapital(digits(e.target.value))} /></label>
        <label>Most a trade may lose, ₹<input className="field-box" inputMode="numeric" placeholder="As set" value={maxLoss} onChange={(e) => setMaxLoss(digits(e.target.value))} /></label>
        <label>Largest position, % of capital<input className="field-box" inputMode="numeric" placeholder="As set" value={maxPosition} onChange={(e) => setMaxPosition(digits(e.target.value))} /></label>
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? 'Replaying the day…' : 'Play it'}</button>
        <button type="button" className="btn btn-quiet" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  )
}

/** The replay's clock: five minutes of session a step. */
export function ReplayPlayer({ replay, onChange, onClose }: { replay: Replay; onChange: (next: (r: Replay | null) => Replay | null) => void; onClose: () => void }) {
  const [speedMs, setSpeedMs] = useState(450)
  useEffect(() => {
    if (!replay.playing) return
    const timer = setInterval(() => {
      onChange((r) => {
        if (!r) return r
        const next = r.minute + 5
        return next > TO ? { ...r, minute: TO, playing: false } : { ...r, minute: next }
      })
    }, speedMs)
    return () => clearInterval(timer)
  }, [replay.playing, speedMs, onChange])

  return (
    <div className="panel replay-player">
      <button
        type="button"
        className="btn btn-primary"
        aria-label={replay.playing ? 'Pause the replay' : 'Play the replay'}
        onClick={() => onChange((r) => r && { ...r, playing: !r.playing, minute: r.minute >= TO ? FROM : r.minute })}
      >
        {replay.playing ? <Pause className="size-4" aria-hidden="true" /> : <Play className="size-4" aria-hidden="true" />}
      </button>
      <input
        type="range"
        aria-label="Time in the replayed session"
        min={FROM}
        max={TO}
        step={5}
        value={replay.minute}
        onChange={(e) => {
          const minute = Number(e.target.value)
          onChange((r) => r && { ...r, minute, playing: false })
        }}
      />
      <b className="replay-clock">{clock12(replay.minute)}</b>
      <select className="field-box" aria-label="Replay speed" value={speedMs} onChange={(e) => setSpeedMs(Number(e.target.value))}>
        <option value={900}>1×</option>
        <option value={450}>2×</option>
        <option value={220}>4×</option>
      </select>
      <button type="button" className="btn" onClick={onClose}><RotateCcw className="size-4" aria-hidden="true" /> Back to today</button>
    </div>
  )
}
