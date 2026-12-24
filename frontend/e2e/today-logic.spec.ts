import { expect, test } from '@playwright/test'
import type { Lane, OrchestratorDecision, OrchestratorTrade } from '../lib/api'
import {
  book,
  clock12,
  dayStrip,
  stopToTarget,
  tradeAt,
  tradeWhat,
  floorFrom,
  laneScale,
  RADAR,
  minutesOf,
  radarAngle,
  radarRadius,
  ribbonBounds,
  sessionDone,
  ribbonPct,
  ribbonPhases,
  stateAt,
  untilWords,
  upTo,
  versusRange,
} from '../lib/today'

// The Today screen's arithmetic (lib/today.ts). No browser, no backend: each case states the answer
// worked out by hand.

function decision(overrides: Partial<OrchestratorDecision>): OrchestratorDecision {
  return {
    id: Math.random().toString(36).slice(2), at: '2026-12-04T09:30:00', day: '2026-12-04', mode: 'replay',
    run_id: 'r', state: 'open', step: 'state', verdict: 'open', agent: 'scheduler-agent', symbol: null,
    playbook: null, reason: 'x', details: {}, ...overrides,
  }
}

test('clock and minutes', () => {
  expect(minutesOf('09:15')).toBe(555)
  expect(minutesOf('2026-12-04T14:45:00')).toBe(885)
  expect([clock12(555), clock12('12:00'), clock12('00:05'), clock12('15:30')]).toEqual(['9:15 AM', '12:00 PM', '12:05 AM', '3:30 PM'])
})

test('the ribbon runs from 8:30 AM to 6 PM', () => {
  expect(ribbonPct('08:30')).toBe(0)
  expect(ribbonPct('18:00')).toBe(100)
  expect(ribbonPct('13:15')).toBe(50)
  expect(ribbonPct('07:00')).toBe(0) // clamped
  expect(ribbonPhases().map((p) => [p.state, clock12(p.from), clock12(p.to)])).toEqual([
    ['pre_open', '8:30 AM', '9:15 AM'],
    ['open', '9:15 AM', '2:45 PM'],
    ['wind_down', '2:45 PM', '3:30 PM'],
    ['post', '3:30 PM', '6:00 PM'],
  ])
})

test('a special session draws its own phases, and the ribbon stretches to take it in', () => {
  const muhurat = ribbonPhases({ opens: '18:15', closes: '19:15', kind: 'special' })
  expect(muhurat.map((p) => [p.state, clock12(p.from), clock12(p.to)])).toEqual([
    ['pre_open', '5:30 PM', '6:15 PM'],
    ['open', '6:15 PM', '7:00 PM'],
    ['wind_down', '7:00 PM', '7:15 PM'],
    ['post', '7:15 PM', '8:15 PM'],
  ])
  expect(ribbonBounds(muhurat)).toEqual({ from: '08:30', to: '20:15' })
  expect(ribbonBounds(ribbonPhases())).toEqual({ from: '08:30', to: '18:00' })
})

test('a replay knows its state from the clock', () => {
  expect([stateAt(minutesOf('09:00')), stateAt(minutesOf('10:00')), stateAt(minutesOf('15:00')), stateAt(minutesOf('16:00')), stateAt(minutesOf('19:00'))])
    .toEqual(['pre_open', 'open', 'wind_down', 'post', 'off'])
})

test('how long until the state changes, in words', () => {
  const now = '2026-12-14T11:05:00'
  expect(untilWords({ state: 'open', until: '2026-12-14T14:45:00', next_state: 'wind_down' }, now)).toBe('3 h 40 min to the last entry, 2:45 PM')
  expect(untilWords({ state: 'pre_open', until: '2026-12-14T09:15:00', next_state: 'open' }, '2026-12-14T09:00:00')).toBe('15 min to the open, 9:15 AM')
  expect(untilWords({ state: 'off', until: null, next_state: null }, now)).toBe('No session is known in the next two weeks.')
  expect(untilWords({ state: 'post', until: null, next_state: null }, now)).toBe('')
  const weekend = untilWords({ state: 'off', until: '2026-12-21T08:30:00', next_state: 'pre_open' }, '2026-12-19T19:00:00')
  expect(weekend).toMatch(/^Next: pre-open on .*21.*8:30 AM$/)
})

test('the floor counts what the decisions say', () => {
  const ds = [
    decision({ step: 'watchlist', verdict: 'chosen', at: '2026-12-04T09:30:00', details: { symbols: ['A', 'B', 'C'] } }),
    decision({ step: 'setup', verdict: 'triggered', symbol: 'B', at: '2026-12-04T09:35:00', details: { side: 'sell', trigger: { price: 99.5 } } }),
    decision({ step: 'setup', verdict: 'triggered', symbol: 'A', at: '2026-12-04T10:10:00', details: { side: 'buy', trigger: { price: 210 } } }),
    decision({ step: 'setup', verdict: 'triggered', symbol: 'A', at: '2026-12-04T10:15:00', details: { side: 'buy' } }), // said once
  ].reverse() // newest first, as the API sends them
  const f = floorFrom(ds, 'open')
  expect(f.watched).toEqual(['A', 'B', 'C'])
  expect(f.breakouts).toEqual([
    { symbol: 'B', side: 'sell', at: '2026-12-04T09:35:00', price: 99.5 },
    { symbol: 'A', side: 'buy', at: '2026-12-04T10:10:00', price: 210 },
  ])
  expect(f.counts).toEqual([218, 3, 2, 0, 0, 0, 0, 0])
  expect(f.live).toEqual([true, true, true, false, false, false, false, false])
  const off = floorFrom([], 'off')
  expect(off.counts).toEqual([0, 0, 0, 0, 0, 0, 0, 0])
  expect(off.live.every((x) => !x)).toBe(true)
})

test('a replay shows only what had happened by its clock', () => {
  const ds = [decision({ at: '2026-12-04T09:30:00' }), decision({ at: '2026-12-04T10:10:00' })]
  expect(upTo(ds, minutesOf('10:00'))).toHaveLength(1)
  expect(upTo(ds, minutesOf('10:10'))).toHaveLength(2)
})

test('a lane is scaled to its bars so far and its range', () => {
  const lane: Lane = { symbol: 'A', opening_range: [100, 110], bars: [['09:15', 104, 108, 101, 106], ['09:20', 106, 120, 105, 118]] }
  const early = laneScale(lane, minutesOf('09:20')) // only the 09:15 bar has closed
  expect(early.lo).toBeCloseTo(100 - 1.2) // range 100..110, padded by 12% of 10
  expect(early.hi).toBeCloseTo(110 + 1.2)
  const later = laneScale(lane, minutesOf('09:25'))
  expect(later.hi).toBeCloseTo(120 + 2.4)
  expect(laneScale({ symbol: 'B', opening_range: null, bars: [] }, 600)).toEqual({ lo: 0, hi: 1 })
})

test('where a price sits against the opening range', () => {
  expect(versusRange(115.5, [100, 110])).toEqual({ where: 'above', pct: expect.closeTo(5, 5) })
  expect(versusRange(95, [100, 110])).toEqual({ where: 'below', pct: expect.closeTo(5, 5) })
  expect(versusRange(105, [100, 110])).toEqual({ where: 'inside', pct: 0 })
  expect(versusRange(105, null)).toEqual({ where: 'unknown', pct: 0 })
})

test('the radar puts the range on the ring, breakouts outside it or in its hole', () => {
  const range: [number, number] = [100, 110]
  expect(radarRadius(105, range)).toBe(RADAR.mid) // the middle of the range: the middle of the ring
  expect(radarRadius(110, range)).toBe(RADAR.mid + RADAR.half) // its high: the ring's outer edge
  expect(radarRadius(100, range)).toBe(RADAR.mid - RADAR.half) // its low: the inner edge
  expect(radarRadius(1000, range)).toBe(RADAR.max) // far out: kept on the spoke
  expect(radarRadius(0, range)).toBe(RADAR.min)
  expect(radarRadius(123, null)).toBe(RADAR.mid) // no range yet
  expect(radarAngle(0, 4)).toBeCloseTo(-Math.PI / 2) // the first spoke at twelve o'clock
  expect(radarAngle(1, 4)).toBeCloseTo(0) // then clockwise
  expect([sessionDone(minutesOf('09:00')), sessionDone(minutesOf('16:00'))]).toEqual([0, 1])
  expect(sessionDone(minutesOf('12:22'))).toBeCloseTo(0.5, 2) // 187 of the session's 375 minutes
})

// ---- the playbooks' trades

function trade(overrides: Partial<OrchestratorTrade>): OrchestratorTrade {
  return {
    id: 't', day: '2026-12-04', mode: 'replay', run_id: 'r', playbook: 'orb', symbol: 'A', side: 'buy', quantity: 10,
    entry_at: '2026-12-04T10:00:00', entry_price: 100, stop: 98, target: 104, flat_by: '15:10', status: 'closed',
    exit_at: '2026-12-04T10:30:00', exit_price: 104, exit_reason: 'target', gross_pnl: 40, costs: 3, net_pnl: 37,
    mark_price: 104, odds: {}, details: {}, instrument: 'equity', contract: null, lot_size: 1, legs: [],
    entry_value: 100, exit_value: 104, mark_value: 104, price_source: null, modelled: false, ...overrides,
  }
}

test('the floor counts each playbook step a setup passed, once a stock', () => {
  const step = (s: string, v: string, symbol = 'A') => decision({ step: s, verdict: v, symbol, playbook: 'orb', at: '2026-12-04T10:00:00' })
  const ds = [
    decision({ step: 'watchlist', verdict: 'chosen', details: { symbols: ['A', 'B'] } }),
    step('signal', 'seen'), step('exit_plan', 'set'), step('odds', 'pass'), step('size', 'pass'), step('risk', 'pass'), step('order', 'filled'),
    step('signal', 'seen', 'B'), step('exit_plan', 'set', 'B'), step('odds', 'skipped', 'B'),
  ]
  const f = floorFrom(ds, 'open')
  expect(f.counts).toEqual([218, 2, 2, 2, 1, 1, 1, 1])
  expect(f.live).toEqual([true, true, true, true, true, true, true, true])
})

test('a trade as it stood at a replay minute', () => {
  const lane: Lane = { symbol: 'A', opening_range: [99, 100], bars: [['10:00', 100, 101, 99.5, 100.5], ['10:05', 100.5, 102, 100, 101.5]] }
  expect(tradeAt(trade({}), minutesOf('09:59'), lane)).toBeNull() // not taken yet
  const open = tradeAt(trade({}), minutesOf('10:10'), lane)!
  expect(open.open).toBe(true)
  expect(open.price).toBe(101.5) // the 10:05 bar's close
  expect(open.pnl).toBeCloseTo(15 - 3) // 1.5 x 10 less the costs so far
  const done = tradeAt(trade({}), minutesOf('10:30'), lane)!
  expect([done.open, done.price, done.pnl]).toEqual([false, 104, 37])
  const short = tradeAt(trade({ side: 'sell', stop: 102, target: 96, status: 'open', exit_at: null, exit_price: null, net_pnl: null, mark_price: 99 }), null)!
  expect([short.open, short.price, short.pnl]).toEqual([true, 99, 7]) // (100 - 99) x 10 - 3
})

test('the stop-to-target bar reads the same for a long and a short', () => {
  expect(stopToTarget({ stop: 98, target: 104 }, 100)).toBeCloseTo(33.33, 1)
  expect(stopToTarget({ stop: 102, target: 96 }, 100)).toBeCloseTo(33.33, 1)
  expect(stopToTarget({ stop: 98, target: 104 }, 90)).toBe(0)
  expect(stopToTarget({ stop: 98, target: 104 }, 110)).toBe(100)
  expect(stopToTarget({ stop: 100, target: 100 }, 100)).toBe(50)
})

test('the day book counts trades, open, won and the net', () => {
  const won = tradeAt(trade({}), null)
  const lost = tradeAt(trade({ id: 'u', exit_price: 98, exit_reason: 'stop', net_pnl: -23 }), null)
  const open = tradeAt(trade({ id: 'v', status: 'open', exit_at: null, exit_price: null, net_pnl: null, mark_price: 101 }), null)
  expect(book([won, lost, open, null])).toEqual({ taken: 3, open: 1, won: 1, net: 37 - 23 + 7, unpriced: 0 })
})

test('a future moves with its underlying; an option is valued from its mark, or at its exit in a replay', () => {
  const lane: Lane = { symbol: 'A', opening_range: [99, 100], bars: [['10:00', 100, 101, 99.5, 100.5], ['10:05', 100.5, 102, 100, 101.5]] }
  const fut = trade({ instrument: 'future', quantity: 800, lot_size: 400, contract: 'A 29 Dec future', status: 'open', exit_at: null, exit_price: null, net_pnl: null })
  expect(tradeAt(fut, minutesOf('10:10'), lane)!.pnl).toBeCloseTo(1.5 * 800 - 3)
  const opt = trade({ instrument: 'option', quantity: 400, lot_size: 400, status: 'open', exit_at: null, exit_price: null, net_pnl: null, entry_value: 12, mark_value: 15 })
  expect(tradeAt(opt, minutesOf('10:10'), lane)!.pnl).toBeNull() // a replay: its value comes at its exit
  expect(tradeAt(opt, null)!.pnl).toBeCloseTo((15 - 12) * 400 - 3) // live: from its mark
  expect(book([tradeAt(opt, minutesOf('10:10'), lane), tradeAt(trade({}), null)])).toEqual({ taken: 2, open: 1, won: 1, net: 37, unpriced: 1 })
  expect(tradeWhat(fut)).toBe('2 lots of 400 · A 29 Dec future')
  expect(tradeWhat(trade({ quantity: 45 }))).toBe('45 shares')
})

test.describe('the top bar\'s strip of the day', () => {
  const session = { opens: '09:15', closes: '15:30', kind: 'regular' as const, name: null }
  const at = (state: 'pre_open' | 'open' | 'wind_down' | 'post' | 'off', now: string, until: string | null = null) => ({
    state, now, until, session: state === 'off' ? null : session,
  })

  test('says the market is open, when it closes, and marks now', () => {
    const strip = dayStrip(at('open', '2026-12-28T12:22:30'), true)
    expect([strip.title, strip.next, strip.open]).toEqual(['Market open', 'Closes 3:30 PM', true])
    // 12:22 is 232 of the 570 minutes from 8:30 AM to 6 PM
    expect(strip.now).toBeCloseTo((232 / 570) * 100, 5)
  })

  test('before the open it says so; after the close it is shut, with now still on the strip', () => {
    expect(dayStrip(at('pre_open', '2026-12-28T08:40:00'), false)).toMatchObject({ title: 'Pre-open', next: 'Opens 9:15 AM', open: false })
    const after = dayStrip(at('post', '2026-12-28T16:00:00', '2026-12-28T18:00:00'), false)
    expect([after.title, after.next]).toEqual(['Market shut', ''])
    expect(after.now).toBeCloseTo((450 / 570) * 100, 5)
  })

  test('on a day off it gives the next opening, 45 minutes after its pre-open begins, and no mark', () => {
    const strip = dayStrip(at('off', '2026-12-25T11:00:00', '2026-12-28T08:30:00'), false)
    expect([strip.title, strip.next, strip.now]).toEqual(['Market shut', 'Opens Mon 28 Dec, 9:15 AM', null])
    expect(dayStrip(at('off', '2026-12-28T07:00:00', '2026-12-28T08:30:00'), false).next).toBe('Opens 9:15 AM')
  })

  test('an answer that could not be read is said, never guessed', () => {
    expect(dayStrip(null, null)).toMatchObject({ title: 'Market hours unknown', next: '', open: false, now: null })
    expect(dayStrip(null, null, true).title).toBe('Checking the market')
    expect(dayStrip(null, true)).toMatchObject({ title: 'Market open', next: '' })
  })
})
