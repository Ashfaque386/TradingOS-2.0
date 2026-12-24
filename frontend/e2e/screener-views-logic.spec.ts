import { readFileSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import type { ScreenerBoard, ScreenerBoardRow, ScreenerOverviewPoint, ScreenerStatus, ScreenerSymbol } from '../lib/api'
import { parseMarkdown, tableCells } from '../lib/markdown'
import {
  boardNotices,
  boardOrder,
  componentBars,
  feedLabel,
  findStocks,
  formatAgo,
  formatDay,
  formatIstTime,
  formatPrice,
  formatScore,
  neighbours,
  offBoardReasons,
  rankChange,
  wsMessageIsNews,
} from '../lib/screener-board'
import { chartLayout, chartSummary, priceDomain, priceTicks, timeTicks, xFor, yFor } from '../lib/screener-chart'
import { breadthShares, moveDomain, scatterLayout, sectorLines } from '../lib/screener-overview'

// What the Screener pages decide, with no browser and no backend (phase d): the notices each state
// calls for, rank changes, component bars, the chart's and the scatter's geometry, and formatting.
// Each case states its answer worked out by hand.

function status(over: Partial<ScreenerStatus> = {}): ScreenerStatus {
  return {
    state: 'running',
    detail: '',
    broker: 'zerodha',
    session: 'regular',
    universe: 200,
    last_sweep_at: null,
    last_minute_at: null,
    baselines_ready: true,
    stale: 0,
    partial_data: false,
    feed: 'polling',
    feed_detail: '',
    last_tick_at: null,
    disclaimer: 'Analytics, not investment advice.',
    ...over,
  }
}

function row(symbol: string, rank: number, over: Partial<ScreenerBoardRow> = {}): ScreenerBoardRow {
  return {
    rank,
    previous_rank: rank,
    symbol,
    sector: 'Banks',
    score: 80 - rank,
    last_price: 100,
    components: { oi: 0.5, momentum: 0.5, price_action: 0.5, volume: 0.5, volatility: 0.5 },
    missing: [],
    efficiency_ratio: 0.5,
    rvol: 1.2,
    ...over,
  }
}

function board(over: Partial<ScreenerBoard> = {}): ScreenerBoard {
  return {
    status: status(),
    live: true,
    as_of: '2026-12-04T10:42:00+05:30',
    day: '2026-12-04',
    session: { kind: 'regular', name: null, closes: '15:30' },
    final: false,
    universe: 200,
    stale: 0,
    partial_data: false,
    baselines_ready: true,
    bullish: [row('SBIN', 1)],
    bearish: [row('TCS', 1)],
    off_board: {},
    disclaimer: 'Analytics, not investment advice.',
    ...over,
  }
}

const ids = (b: ScreenerBoard) => boardNotices(b).map((n) => n.id)

test.describe('the notices a board calls for', () => {
  test('a live, complete board needs none', () => {
    expect(boardNotices(board())).toEqual([])
  })

  test('switched off: one notice, the server’s own words', () => {
    const b = board({ status: status({ state: 'off', detail: 'The minute Screener is switched off (Settings > Operating values).' }), as_of: null, live: false, bullish: [], bearish: [] })
    expect(boardNotices(b)).toEqual([
      { id: 'state-off', tone: 'info', title: 'Switched off', body: 'The minute Screener is switched off (Settings > Operating values).' },
    ])
  })

  test('no broker and an expired token are errors; the token one explains the daily expiry when the server gives no detail', () => {
    expect(boardNotices(board({ status: status({ state: 'no_broker', detail: 'No broker is connected.' }), as_of: null, live: false }))[0].tone).toBe('error')
    const [notice] = boardNotices(board({ status: status({ state: 'token_expired', detail: '' }), as_of: null, live: false }))
    expect(notice).toMatchObject({ tone: 'error', title: 'Broker session expired' })
    expect(notice.body).toContain('06:00 IST')
  })

  test('market closed with the final board: says so and names the day', () => {
    const b = board({ status: status({ state: 'closed', detail: 'Market closed: the board shows the final snapshot of 2026-12-04.' }), live: false, final: true })
    expect(ids(b)).toEqual(['state-closed', 'final'])
    expect(boardNotices(b)[1].title).toBe('Final board of Fri, 4 Dec 2026')
  })

  test('a board left over from an interrupted session is marked not live, with its time', () => {
    const b = board({ status: status({ state: 'token_expired', detail: 'The Zerodha session expired at 06:00 IST.' }), live: false, final: false })
    expect(ids(b)).toEqual(['state-token_expired', 'not-live'])
    expect(boardNotices(b)[1].title).toBe('Last board, Fri, 4 Dec 2026 at 10:42 IST')
  })

  test('running with nothing written yet: waiting for the first minute', () => {
    expect(ids(board({ as_of: null, live: false, bullish: [], bearish: [] }))).toEqual(['first-minute'])
  })

  test('every stock warming up: one warm-up notice; a mix of reasons: a generic one', () => {
    const warm = board({ bullish: [], bearish: [], off_board: { SBIN: 'warming up (scores start at 09:30)', TCS: 'warming up (scores start at 09:30)' } })
    expect(ids(warm)).toEqual(['warming-up'])
    const mixed = board({ bullish: [], bearish: [], off_board: { SBIN: 'choppy', TCS: 'warming up (scores start at 09:30)' } })
    expect(ids(mixed)).toEqual(['no-rows'])
  })

  test('history still loading, partial data and stale quotes', () => {
    expect(ids(board({ baselines_ready: false }))).toEqual(['baselines'])
    const partial = boardNotices(board({ partial_data: true, stale: 41, universe: 200 }))
    expect(partial.map((n) => [n.id, n.tone])).toEqual([['partial', 'warning']])
    expect(partial[0].body).toContain('41 of 200 stocks')
    expect(boardNotices(board({ stale: 3 }))[0].title).toBe('3 stocks have a stale quote')
    expect(boardNotices(board({ stale: 1 }))[0].title).toBe('1 stock has a stale quote')
  })

  test('streaming chosen but polling: one info notice in the server’s words; streaming or plain polling: none', () => {
    const detail = 'The live stream is reconnecting after a drop. Quotes are read every 5 seconds.'
    expect(boardNotices(board({ status: status({ feed: 'polling', feed_detail: detail }) }))).toEqual([
      { id: 'feed', tone: 'info', title: 'Reading quotes every 5 seconds', body: detail },
    ])
    expect(boardNotices(board({ status: status({ feed: 'streaming' }) }))).toEqual([])
    expect(boardNotices(board({ status: status({ feed: 'polling' }) }))).toEqual([])
    // Not running: the state notice alone, never a feed notice on a closed market.
    const closed = board({ status: status({ state: 'closed', detail: 'Market closed.', feed_detail: detail }), live: false, final: true })
    expect(ids(closed)).toEqual(['state-closed', 'final'])
  })

  test('the feed in words, for the status line', () => {
    expect(feedLabel({ feed: 'streaming' })).toBe('live stream (Zerodha)')
    expect(feedLabel({ feed: 'polling' })).toBe('quotes every 5 s')
  })
})

test.describe('a row', () => {
  test('rank change: new, up, down, same (a smaller rank is higher)', () => {
    expect(rankChange({ rank: 4, previous_rank: null })).toEqual({ kind: 'new', short: 'New', label: 'New on this board' })
    expect(rankChange({ rank: 3, previous_rank: 5 })).toEqual({ kind: 'up', by: 2, short: '▲ 2', label: 'Up 2 from rank 5' })
    expect(rankChange({ rank: 4, previous_rank: 2 })).toEqual({ kind: 'down', by: 2, short: '▼ 2', label: 'Down 2 from rank 2' })
    expect(rankChange({ rank: 7, previous_rank: 7 }).kind).toBe('same')
  })

  test('component bars: clipped to 0..1, a missing one is null and named, never 0', () => {
    const bars = componentBars({ oi: null, momentum: 0.724, price_action: 1.2, volume: -0.1, volatility: 0.5 }, ['OI'])
    expect(bars.map((b) => [b.key, b.percent])).toEqual([
      ['oi', null],
      ['momentum', 72],
      ['price_action', 100],
      ['volume', 0],
      ['volatility', 50],
    ])
    expect(bars.map((b) => b.weight)).toEqual([0.25, 0.25, 0.2, 0.15, 0.15])
    expect(bars[0].text).toBe('OI not computed')
    expect(bars[1].text).toBe('Momentum 72 of 100')
    // Named missing wins over a stray value; an absent key is missing too.
    expect(componentBars({ momentum: 0.4 }, ['momentum'])[1].value).toBeNull()
    expect(componentBars({}, [])[4].value).toBeNull()
  })
})

test.describe('finding a stock and moving between stocks', () => {
  const b = board({
    bullish: [row('SBIN', 2), row('SBICARD', 1)],
    bearish: [row('TCS', 1)],
    off_board: { BSE: 'choppy', ASBANK: 'insufficient data: no daily ATR', IDBI: 'insufficient data: fewer than 3 components', ZEEL: 'score 0' },
  })

  test('matches anywhere in the symbol, those starting with it first, then A to Z', () => {
    expect(findStocks(b, 'sb').map((s) => s.symbol)).toEqual(['SBICARD', 'SBIN', 'ASBANK'])
    expect(findStocks(b, '  ')).toEqual([])
    expect(findStocks(b, 'bse')).toEqual([{ symbol: 'BSE', where: 'off', reason: 'choppy' }])
    expect(findStocks(b, 'tcs')[0]).toMatchObject({ where: 'bearish', rank: 1 })
  })

  test('off-board reasons are grouped, "insufficient data: …" as one', () => {
    expect(offBoardReasons(b.off_board)).toEqual([
      { reason: 'insufficient data', count: 2 },
      { reason: 'choppy', count: 1 },
      { reason: 'score 0', count: 1 },
    ])
  })

  test('board order: bullish by rank, bearish by rank, the rest A to Z; neighbours stop at the ends', () => {
    const order = boardOrder(b)
    expect(order).toEqual(['SBICARD', 'SBIN', 'TCS', 'ASBANK', 'BSE', 'IDBI', 'ZEEL'])
    expect(neighbours(order, 'TCS')).toEqual({ previous: 'SBIN', next: 'ASBANK' })
    expect(neighbours(order, 'SBICARD')).toEqual({ previous: null, next: 'SBIN' })
    expect(neighbours(order, 'ZEEL')).toEqual({ previous: 'IDBI', next: null })
    expect(neighbours(order, 'NOPE')).toEqual({ previous: null, next: null })
  })
})

test.describe('formatting', () => {
  test('prices in Indian grouping, scores whole, a dash for nothing', () => {
    expect(formatPrice(1234567.5)).toBe('12,34,567.50')
    expect(formatPrice(null)).toBe('—')
    expect(formatPrice(Number.NaN)).toBe('—')
    expect(formatScore(71.6)).toBe('72')
    expect(formatScore(null)).toBe('—')
  })

  test('times in IST whatever zone they were written in', () => {
    expect(formatIstTime('2026-12-04T04:12:00Z')).toBe('09:42 IST')
    expect(formatIstTime('2026-12-04T09:42:00+05:30')).toBe('09:42 IST')
    expect(formatIstTime(null)).toBe('—')
    expect(formatIstTime('not a time')).toBe('—')
    expect(formatDay('2026-12-04')).toBe('Fri, 4 Dec 2026')
    expect(formatDay(null)).toBe('an unknown day')
  })

  test('how long ago', () => {
    const now = new Date('2026-12-04T05:00:00Z')
    expect(formatAgo('2026-12-04T04:59:48Z', now)).toBe('12 s ago')
    expect(formatAgo('2026-12-04T04:57:00Z', now)).toBe('3 min ago')
    expect(formatAgo('2026-12-04T02:30:00Z', now)).toBe('2 h ago')
    expect(formatAgo(null, now)).toBe('never')
  })
})

test.describe('the /ws/screener channel', () => {
  const current = { status: { state: 'running' as const, detail: '' }, as_of: '2026-12-04T10:42:00+05:30', final: false }

  test('a new minute, the final board or a changed status is news; the same again is not', () => {
    expect(wsMessageIsNews({ type: 'board', board: { as_of: '2026-12-04T10:43:00+05:30', final: false } }, current)).toBe(true)
    expect(wsMessageIsNews({ type: 'board', board: { as_of: current.as_of, final: true } }, current)).toBe(true)
    expect(wsMessageIsNews({ type: 'board', board: { as_of: current.as_of, final: false } }, current)).toBe(false)
    expect(wsMessageIsNews({ type: 'status', status: { state: 'closed', detail: 'Market closed.' } }, current)).toBe(true)
    expect(wsMessageIsNews({ type: 'status', status: { state: 'running', detail: '' } }, current)).toBe(false)
    expect(wsMessageIsNews({ type: 'status', status: { state: 'running', detail: '' } }, null)).toBe(true)
  })
})

// Five bars from 09:28 to 09:32 IST, low 100, high 110.
const BARS: ScreenerSymbol['bars'] = [
  ['2026-12-04T09:28:00+05:30', 101, 103, 100, 102, 1000, null],
  ['2026-12-04T09:29:00+05:30', 102, 105, 101, 104, 1000, null],
  ['2026-12-04T09:30:00+05:30', 104, 110, 103, 109, 1000, null],
  ['2026-12-04T09:31:00+05:30', 109, 109, 105, 106, 1000, null],
  ['2026-12-04T09:32:00+05:30', 106, 108, 104, 107, 1000, null],
]

function block(over: Partial<ScreenerSymbol['order_blocks'][number]> = {}): ScreenerSymbol['order_blocks'][number] {
  return {
    direction: 1,
    status: 'fresh',
    top: 103,
    bottom: 101,
    event_kind: 'bos',
    has_fvg: false,
    prior_session: false,
    formed_at: '2026-12-04T09:30:00+05:30',
    candle_at: '2026-12-04T09:29:00+05:30',
    tested_at: null,
    mitigated_at: null,
    ...over,
  }
}

test.describe('chart geometry', () => {
  test('the price range is the bars’ low to high, 4% wider each side; a flat range gets ±0.5%', () => {
    const d = priceDomain(BARS)!
    expect(d.min).toBeCloseTo(99.6, 9)
    expect(d.max).toBeCloseTo(110.4, 9)
    expect(priceDomain([['2026-12-04T09:28:00+05:30', 100, 100, 100, 100, 0, null]])).toEqual({ min: 99.5, max: 100.5 })
    expect(priceDomain([])).toBeNull()
  })

  test('scales: the middle price is half way down, the first bar sits in the middle of its slot', () => {
    expect(yFor(105, { min: 100, max: 110 }, 0, 200)).toBe(100)
    expect(yFor(110, { min: 100, max: 110 }, 0, 200)).toBe(0)
    expect(xFor(0, 10, 0, 100)).toBe(5)
    expect(xFor(9, 10, 0, 100)).toBe(95)
  })

  test('price ticks step by 1, 2 or 5 times a power of ten', () => {
    // (110.4 - 99.6) / 5 = 2.16, so the step is 5.
    expect(priceTicks({ min: 99.6, max: 110.4 }, 5)).toEqual([100, 105, 110])
    // 0.216 -> 0.5
    expect(priceTicks({ min: 9.96, max: 11.04 }, 5)).toEqual([10, 10.5, 11])
  })

  test('time ticks fall on whole half hours IST', () => {
    expect(timeTicks(BARS)).toEqual([{ index: 2, label: '09:30' }])
    expect(timeTicks(BARS, 60)).toEqual([])
  })

  test('order blocks start at their candle, end where mitigated, and one off the range is listed instead', () => {
    const detail = {
      bars: BARS,
      order_blocks: [
        block(),
        block({ status: 'mitigated', mitigated_at: '2026-12-04T09:31:00+05:30' }),
        block({ prior_session: true, formed_at: null, candle_at: null, top: 112, bottom: 109 }),
        block({ direction: -1, top: 130, bottom: 125 }),
      ],
      liquidity: [],
      support: [],
      resistance: [],
    }
    // width 160 with pads 8 / 64: a plot from 8 to 96, five slots of 17.6.
    const layout = chartLayout(detail, 160, 200)!
    const [fresh, mitigated, prior] = layout.zones
    expect(layout.zones).toHaveLength(3)
    expect(fresh.x1).toBeCloseTo(8 + 17.6, 9)
    expect(fresh.x2).toBeCloseTo(96, 9)
    expect(mitigated.x2).toBeCloseTo(8 + 4 * 17.6, 9)
    expect(prior.x1).toBeCloseTo(8, 9)
    expect(prior.clipped).toBe(true)
    expect(fresh.clipped).toBe(false)
    expect(prior.label).toBe('Demand block, fresh, from the previous session')
    expect(layout.offChart).toEqual([{ label: 'Supply block, fresh', price: 125, side: 'above' }])
  })

  test('liquidity runs from when it was known to its sweep; support and resistance span the chart', () => {
    const detail = {
      bars: BARS,
      order_blocks: [],
      liquidity: [
        { kind: 'prev_high', side: 'buy', level: 108, bottom: 107.9, top: 108.1, status: 'swept', known_at: null, event_at: '2026-12-04T09:30:00+05:30' },
        { kind: 'equal_lows', side: 'sell', level: 101, bottom: 100.9, top: 101.1, status: 'untouched', known_at: '2026-12-04T09:29:00+05:30', event_at: null },
        { kind: 'or_low', side: 'sell', level: 90, bottom: 89.9, top: 90.1, status: 'untouched', known_at: null, event_at: null },
      ],
      support: [{ price: 104, reasons: ['vwap', 'swing low'] }],
      resistance: [{ price: 111, reasons: ['previous high'] }],
    }
    const layout = chartLayout(detail, 160, 200)!
    expect(layout.liquidity.map((l) => [l.label, l.dashed])).toEqual([
      ['Previous high (swept)', true],
      ['Equal lows (untouched)', false],
    ])
    expect(layout.liquidity[0].x1).toBeCloseTo(8, 9)
    expect(layout.liquidity[0].x2).toBeCloseTo(8 + 3 * 17.6, 9)
    expect(layout.levels).toHaveLength(1)
    expect(layout.levels[0]).toMatchObject({ label: 'Support: vwap, swing low', tone: 'support', x1: 8, x2: 96 })
    expect(layout.offChart.map((o) => [o.label, o.side])).toEqual([
      ['Opening-range low (untouched)', 'below'],
      ['Resistance: previous high', 'above'],
    ])
  })

  test('candles: rising ones are marked up and every body has height', () => {
    const layout = chartLayout({ bars: BARS, order_blocks: [], liquidity: [], support: [], resistance: [] }, 160, 200)!
    expect(layout.candles.map((c) => c.up)).toEqual([true, true, true, false, true])
    for (const c of layout.candles) expect(c.yLow).toBeGreaterThanOrEqual(c.yHigh)
    expect(layout.timeTicks.map((t) => t.label)).toEqual(['09:30'])
  })

  test('the summary a screen reader hears', () => {
    const text = chartSummary({ symbol: 'SBIN', bars: BARS, order_blocks: [block()], liquidity: [], support: [], resistance: [], last_price: 107 })
    expect(text).toBe(
      'SBIN, 5 one-minute candles: opened 101.00, last 107.00, range 100.00 to 110.00. 1 order blocks, 0 liquidity levels, 0 support and 0 resistance levels, listed below the chart.',
    )
  })
})

test.describe('overview geometry', () => {
  const point = (symbol: string, x: number | null, y: number | null, rvol: number | null = 1): ScreenerOverviewPoint => ({ symbol, sector: null, x, y, rvol, change: 0 })

  test('the move axis is symmetric, at least ±1 ATR, rounded up to half an ATR', () => {
    expect(moveDomain([point('A', 0.3, 1), point('B', -1.7, 1)])).toBe(2)
    expect(moveDomain([point('A', 0.2, 1)])).toBe(1)
    expect(moveDomain([])).toBe(1)
  })

  test('stocks without a move or a score are not plotted, and are listed', () => {
    const layout = scatterLayout([point('UP', 1, 80, 2), point('DOWN', -1, -60, null), point('NOMOVE', null, 40), point('NOSCORE', 0.5, null), point('FLAT', 0, 0)], 300, 248, 1)
    expect(layout.notPlotted).toEqual(['NOMOVE', 'NOSCORE'])
    expect(layout.dots.map((d) => [d.symbol, d.tone, d.labelled])).toEqual([
      ['UP', 'bull', true],
      ['DOWN', 'bear', true],
      ['FLAT', 'chop', false],
    ])
    // Plot 44..286 across, 14..214 up; span ±1 so x = 0 is at 165, y = 0 at 114.
    expect(layout.zero).toEqual({ x: 165, y: 114 })
    expect(layout.dots[0]).toMatchObject({ cx: 286, cy: 114 - 0.8 * 100, r: 5 })
    expect(layout.dots[1].r).toBe(4)
    // A label near the right edge goes to the dot's left, so it is not cut off.
    expect(layout.dots.map((d) => d.labelSide)).toEqual(['left', 'right', 'right'])
    expect(layout.dots[0].text).toBe('UP: +1.00 ATR, strength +80, relative volume 2.0')
    expect(layout.xTicks.map((t) => t.label)).toEqual(['-1', '-0.5', '0', '+0.5', '+1'])
  })

  test('breadth shares in whole tenths of a percent; nothing counted gives null', () => {
    expect(breadthShares({ advancers: 3, decliners: 1, unchanged: 0 })).toEqual({ advancers: 75, decliners: 25, unchanged: 0, total: 4 })
    expect(breadthShares({ advancers: 1, decliners: 1, unchanged: 1 })).toEqual({ advancers: 33.3, decliners: 33.3, unchanged: 33.3, total: 3 })
    expect(breadthShares({ advancers: 0, decliners: 0, unchanged: 0 })).toBeNull()
  })

  test('sectors by median move, n/a last, with leading and lagging marked', () => {
    const rows = [
      { sector: 'IT', members: 10, median_move: -0.4, advancers_share: 0.2, mean_strength: -30 },
      { sector: 'Banks', members: 12, median_move: 0.9, advancers_share: 0.8, mean_strength: 40 },
      { sector: 'Media', members: 2, median_move: null, advancers_share: null, mean_strength: null },
      { sector: 'Auto', members: 8, median_move: 0.1, advancers_share: 0.5, mean_strength: 5 },
    ]
    expect(sectorLines(rows, ['Banks'], ['IT']).map((r) => [r.sector, r.standing])).toEqual([
      ['Banks', 'leading'],
      ['Auto', null],
      ['IT', 'lagging'],
      ['Media', null],
    ])
  })
})

test.describe('the Method page and its Markdown', () => {
  test('the page’s copy of docs/screener/screener-method.md is the document itself', () => {
    const doc = readFileSync(path.resolve(__dirname, '../../docs/screener/screener-method.md'), 'utf8')
    const copy = JSON.parse(readFileSync(path.resolve(__dirname, '../lib/screener-method.generated.json'), 'utf8'))
    expect(copy.markdown, 'run: node scripts/export-screener-method.mjs').toBe(doc)
  })

  test('a pipe table becomes a table block; a pipe in code or escaped stays in its cell', () => {
    const blocks = parseMarkdown('Intro\n\n| Name | Value |\n|---|:---:|\n| `a|b` | 1 \\| 2 |\n| **bold** | x |\n\nAfter')
    expect(blocks.map((b) => b.kind)).toEqual(['paragraph', 'table', 'paragraph'])
    expect(blocks[1]).toEqual({
      kind: 'table',
      header: [[{ kind: 'text', text: 'Name' }], [{ kind: 'text', text: 'Value' }]],
      rows: [
        [[{ kind: 'code', text: 'a|b' }], [{ kind: 'text', text: '1 | 2' }]],
        [[{ kind: 'bold', text: 'bold' }], [{ kind: 'text', text: 'x' }]],
      ],
    })
    expect(tableCells('| a | b |')).toEqual(['a', 'b'])
  })

  test('a row of pipes without a divider under it is a paragraph, not a table', () => {
    expect(parseMarkdown('| not | a table |').map((b) => b.kind)).toEqual(['paragraph'])
  })

  test('the method document has its tables and no row loses a cell', () => {
    const blocks = parseMarkdown(readFileSync(path.resolve(__dirname, '../../docs/screener/screener-method.md'), 'utf8'))
    const tables = blocks.filter((b) => b.kind === 'table')
    expect(tables.length).toBeGreaterThanOrEqual(5)
    for (const table of tables) {
      if (table.kind !== 'table') continue
      for (const r of table.rows) expect(r.every((cell) => cell.length > 0)).toBe(true)
    }
  })
})
