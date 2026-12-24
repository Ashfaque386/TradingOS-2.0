'use client'

import { useEffect, useState, type ReactNode } from 'react'
import { BrandMark } from '@/components/shell/brand-mark'

// The frame both sign-in pages share: what the app is, a ribbon of NSE's trading day with where
// India's clock stands on it, and the form. The ribbon does not say whether the market is open: the
// browser does not know the holiday calendar, so it shows the hours and the time, not a verdict.

const DAY_START = 9 * 60 // 9:00 AM IST, the ribbon's left edge
const DAY_END = 16 * 60 // 4:00 PM IST, its right edge
const PRE_OPEN = 9 * 60
const OPEN = 9 * 60 + 15
const CLOSE = 15 * 60 + 30

function istMinutes(now: Date): number {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(now)
  const pick = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0)
  return pick('hour') * 60 + pick('minute')
}

function istClock(now: Date): string {
  return new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', hour: 'numeric', minute: '2-digit', weekday: 'short' }).format(now)
}

const share = (minutes: number) => ((minutes - DAY_START) / (DAY_END - DAY_START)) * 100

function SessionRibbon() {
  const [now, setNow] = useState<Date | null>(null)
  // The time is read after the page mounts (the server's clock and render would not match it).
  useEffect(() => {
    const first = window.setTimeout(() => setNow(new Date()), 0)
    const timer = window.setInterval(() => setNow(new Date()), 30_000)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [])
  const minutes = now ? istMinutes(now) : null
  const inside = minutes !== null && minutes >= DAY_START && minutes <= DAY_END
  return (
    <figure className="signin-ribbon" aria-label="NSE's trading day, in India time">
      <div className="signin-ribbon-track">
        <span className="signin-ribbon-pre" style={{ left: `${share(PRE_OPEN)}%`, width: `${share(OPEN) - share(PRE_OPEN)}%` }} />
        <span className="signin-ribbon-session" style={{ left: `${share(OPEN)}%`, width: `${share(CLOSE) - share(OPEN)}%` }} />
        {inside && minutes !== null && <span className="signin-ribbon-now" style={{ left: `${share(minutes)}%` }} />}
      </div>
      <div className="signin-ribbon-scale" aria-hidden="true">
        <span style={{ left: `${share(OPEN)}%` }}>9:15</span>
        <span style={{ left: `${share(CLOSE)}%` }}>3:30</span>
      </div>
      <figcaption>
        Regular session 9:15 AM to 3:30 PM IST, pre-open from 9:00.
        {now && <> It is {istClock(now)} in India.</>}
      </figcaption>
    </figure>
  )
}

export function AuthFrame({ titleId, title, lead, children }: { titleId: string; title: string; lead: ReactNode; children: ReactNode }) {
  return (
    <main className="signin">
      <section className="signin-about" aria-label="About TradingOS">
        <p className="signin-mark"><BrandMark />TradingOS</p>
        <p className="signin-pitch">
          An orchestrator that watches NSE&apos;s F&amp;O stocks through the session, plans each trade&apos;s exit and odds before it
          sizes it, and trades on paper until you say otherwise.
        </p>
        <SessionRibbon />
      </section>
      <section className="signin-card" aria-labelledby={titleId}>
        <h1 id={titleId}>{title}</h1>
        <p className="signin-lead">{lead}</p>
        {children}
      </section>
    </main>
  )
}
