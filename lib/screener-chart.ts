// The Order Block Chart's geometry, with no browser: candles, order-block zones, liquidity lines,
// support and resistance, and both axes, in SVG user units for a given width and height. Nothing
// here makes up a price: every shape comes from a bar or a level the server sent, and anything
// outside the bars' own price range is listed as off the chart instead of stretching it.

import type { ScreenerSymbol } from './api'
import { istMinuteOfDay, formatPrice } from './screener-board'

export type ChartBar = ScreenerSymbol['bars'][number]
export type Pad = { top: number; right: number; bottom: number; left: number }
export const CHART_PAD: Pad = { top: 12, right: 64, bottom: 26, left: 8 }

export type Domain = { min: number; max: number }

/** The bars' low-to-high range, 4% wider on each side; a flat range gets ±0.5% so it has height. */
export function priceDomain(bars: ChartBar[]): Domain | null {
  if (bars.length === 0) return null
  let min = Infinity
  let max = -Infinity
  for (const [, , high, low] of bars) {
    if (low < min) min = low
    if (high > max) max = high
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null
  const span = max - min
  const pad = span > 0 ? span * 0.04 : Math.max(Math.abs(max) * 0.005, 0.01)
  return { min: min - pad, max: max + pad }
}

export function yFor(price: number, domain: Domain, top: number, bottom: number): number {
  return bottom - ((price - domain.min) / (domain.max - domain.min)) * (bottom - top)
}

/** The centre of bar `index`'s slot, `count` equal slots between `left` and `right`. */
export function xFor(index: number, count: number, left: number, right: number): number {
  return left + ((index + 0.5) * (right - left)) / Math.max(count, 1)
}

/** The bar at exactly this time, or null (no time, or one not on these bars). */
export function indexAt(bars: ChartBar[], iso: string | null): number | null {
  if (!iso) return null
  const at = new Date(iso).getTime()
  const found = bars.findIndex(([time]) => new Date(time).getTime() === at)
  return found < 0 ? null : found
}

/** Round tick steps (1, 2 or 5 times a power of ten) giving about `target` lines inside the domain. */
export function priceTicks(domain: Domain, target = 5): number[] {
  const raw = (domain.max - domain.min) / Math.max(target, 1)
  if (!(raw > 0)) return []
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? 10 * power
  const ticks: number[] = []
  for (let v = Math.ceil(domain.min / step) * step; v <= domain.max + step * 1e-9; v += step) ticks.push(Number(v.toFixed(10)))
  return ticks
}

/** The bars that fall on a whole `everyMinutes` IST (09:30, 10:00, …), labelled HH:MM. */
export function timeTicks(bars: ChartBar[], everyMinutes = 30): { index: number; label: string }[] {
  const out: { index: number; label: string }[] = []
  bars.forEach(([time], index) => {
    const minute = istMinuteOfDay(time)
    if (minute !== null && minute % everyMinutes === 0) {
      out.push({ index, label: `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}` })
    }
  })
  return out
}

export type Candle = { index: number; x: number; width: number; yHigh: number; yLow: number; yTop: number; yBottom: number; up: boolean }
export type Zone = {
  x1: number
  x2: number
  y1: number
  y2: number
  direction: 1 | -1
  status: string
  label: string
  /** The zone runs past the top or bottom of the price range and is cut there. */
  clipped: boolean
}
export type HLine = { x1: number; x2: number; y: number; price: number; label: string; tone: string; dashed: boolean }
export type OffChart = { label: string; price: number; side: 'above' | 'below' }

export type ChartLayout = {
  width: number
  height: number
  plot: { left: number; right: number; top: number; bottom: number }
  domain: Domain
  candles: Candle[]
  zones: Zone[]
  liquidity: HLine[]
  levels: HLine[]
  priceTicks: { y: number; label: string }[]
  timeTicks: { x: number; label: string }[]
  offChart: OffChart[]
}

const LIQUIDITY_NAMES: Record<string, string> = {
  equal_highs: 'Equal highs',
  equal_lows: 'Equal lows',
  prev_high: 'Previous high',
  prev_low: 'Previous low',
  or_high: 'Opening-range high',
  or_low: 'Opening-range low',
}

export function liquidityName(kind: string): string {
  return LIQUIDITY_NAMES[kind] ?? kind.replace(/_/g, ' ')
}

export function blockName(block: { direction: number; status: string; prior_session: boolean; has_fvg: boolean }): string {
  const side = block.direction > 0 ? 'Demand' : 'Supply'
  const parts = [`${side} block, ${block.status}`]
  if (block.has_fvg) parts.push('with a fair-value gap')
  if (block.prior_session) parts.push('from the previous session')
  return parts.join(', ')
}

/** Everything the chart draws, for a plot `width` × `height` (SVG user units = CSS pixels). */
export function chartLayout(detail: Pick<ScreenerSymbol, 'bars' | 'order_blocks' | 'liquidity' | 'support' | 'resistance'>, width: number, height: number, pad: Pad = CHART_PAD): ChartLayout | null {
  const { bars } = detail
  const domain = priceDomain(bars)
  if (!domain) return null
  const plot = { left: pad.left, right: width - pad.right, top: pad.top, bottom: height - pad.bottom }
  const n = bars.length
  const slot = (plot.right - plot.left) / n
  const y = (p: number) => yFor(p, domain, plot.top, plot.bottom)
  const x = (i: number) => xFor(i, n, plot.left, plot.right)
  const clampY = (p: number) => y(Math.min(domain.max, Math.max(domain.min, p)))
  const offChart: OffChart[] = []
  const outside = (label: string, price: number): boolean => {
    if (price > domain.max) offChart.push({ label, price, side: 'above' })
    else if (price < domain.min) offChart.push({ label, price, side: 'below' })
    else return false
    return true
  }

  const candles: Candle[] = bars.map(([, open, high, low, close], index) => ({
    index,
    x: x(index),
    width: Math.max(1, Math.min(slot * 0.7, 9)),
    yHigh: y(high),
    yLow: y(low),
    yTop: y(Math.max(open, close)),
    yBottom: y(Math.min(open, close)),
    up: close >= open,
  }))

  const zones: Zone[] = []
  for (const block of detail.order_blocks) {
    const label = blockName(block)
    if (block.bottom > domain.max) {
      offChart.push({ label, price: block.bottom, side: 'above' })
      continue
    }
    if (block.top < domain.min) {
      offChart.push({ label, price: block.top, side: 'below' })
      continue
    }
    const start = block.prior_session ? 0 : (indexAt(bars, block.candle_at) ?? indexAt(bars, block.formed_at) ?? 0)
    const end = indexAt(bars, block.mitigated_at) ?? n - 1
    zones.push({
      x1: x(start) - slot / 2,
      x2: x(Math.max(start, end)) + slot / 2,
      y1: clampY(block.top),
      y2: clampY(block.bottom),
      direction: block.direction > 0 ? 1 : -1,
      status: block.status,
      label,
      clipped: block.top > domain.max || block.bottom < domain.min,
    })
  }

  const liquidity: HLine[] = []
  for (const level of detail.liquidity) {
    const label = `${liquidityName(level.kind)} (${level.status})`
    if (outside(label, level.level)) continue
    const start = indexAt(bars, level.known_at) ?? 0
    const settled = level.status === 'swept' || level.status === 'broken'
    const end = settled ? (indexAt(bars, level.event_at) ?? n - 1) : n - 1
    liquidity.push({ x1: x(start) - slot / 2, x2: x(Math.max(start, end)) + slot / 2, y: y(level.level), price: level.level, label, tone: 'liquidity', dashed: settled })
  }

  const levels: HLine[] = []
  for (const [list, tone, name] of [
    [detail.support, 'support', 'Support'],
    [detail.resistance, 'resistance', 'Resistance'],
  ] as const) {
    for (const level of list) {
      const label = `${name}: ${level.reasons.join(', ')}`
      if (outside(label, level.price)) continue
      levels.push({ x1: plot.left, x2: plot.right, y: y(level.price), price: level.price, label, tone, dashed: true })
    }
  }

  // Half-hour labels need about 55 px between them; on a narrow chart, whole hours.
  const every = slot * 30 >= 55 ? 30 : 60
  return {
    width,
    height,
    plot,
    domain,
    candles,
    zones,
    liquidity,
    levels,
    priceTicks: priceTicks(domain, Math.max(2, Math.round((plot.bottom - plot.top) / 60))).map((p) => ({ y: y(p), label: formatPrice(p) })),
    timeTicks: timeTicks(bars, every).map((t) => ({ x: x(t.index), label: t.label })),
    offChart,
  }
}

/** One sentence for a screen reader: what the chart shows, in numbers. */
export function chartSummary(detail: Pick<ScreenerSymbol, 'symbol' | 'bars' | 'order_blocks' | 'liquidity' | 'support' | 'resistance' | 'last_price'>): string {
  const n = detail.bars.length
  if (n === 0) return `${detail.symbol}: no bars.`
  const first = detail.bars[0][1]
  const lows = Math.min(...detail.bars.map((b) => b[3]))
  const highs = Math.max(...detail.bars.map((b) => b[2]))
  return (
    `${detail.symbol}, ${n} one-minute candles: opened ${formatPrice(first)}, last ${formatPrice(detail.last_price)}, ` +
    `range ${formatPrice(lows)} to ${formatPrice(highs)}. ${detail.order_blocks.length} order blocks, ` +
    `${detail.liquidity.length} liquidity levels, ${detail.support.length} support and ${detail.resistance.length} resistance levels, listed below the chart.`
  )
}
