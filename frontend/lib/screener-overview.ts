// Markets > Overview's geometry and tables, with no browser: the scatter of every stock (its move
// in daily ATRs across, its signed strength up), breadth shares and the sector table. A stock with
// no move or no score is counted as "not plotted", never put at zero.

import type { ScreenerOverview, ScreenerOverviewPoint, ScreenerSectorRow } from './api'
import { formatRatio } from './screener-board'

export type ScatterPad = { top: number; right: number; bottom: number; left: number }
export const SCATTER_PAD: ScatterPad = { top: 14, right: 14, bottom: 34, left: 44 }
/** Room a symbol label needs beside its dot, in px (12 px text, up to ~10 characters). */
const LABEL_ROOM = 90
const LABEL_LINE = 14

/** Symmetric around 0, at least ±1 ATR, rounded up to the next half ATR. */
export function moveDomain(points: Pick<ScreenerOverviewPoint, 'x'>[]): number {
  let max = 0
  for (const { x } of points) if (typeof x === 'number' && Number.isFinite(x)) max = Math.max(max, Math.abs(x))
  return Math.max(1, Math.ceil(max * 2) / 2)
}

export type ScatterDot = {
  symbol: string
  sector: string | null
  cx: number
  cy: number
  r: number
  tone: 'bull' | 'bear' | 'chop'
  /** Shown beside the dot: the strongest few on each side. */
  labelled: boolean
  /** Which side of the dot the label goes: to its left near the right edge, so it is not cut off. */
  labelSide: 'right' | 'left'
  text: string
}

export type ScatterLayout = {
  dots: ScatterDot[]
  notPlotted: string[]
  xTicks: { x: number; label: string }[]
  yTicks: { y: number; label: string }[]
  zero: { x: number; y: number }
  plot: { left: number; right: number; top: number; bottom: number }
}

export function moveText(x: number | null): string {
  if (x === null || !Number.isFinite(x)) return 'no move'
  return `${x > 0 ? '+' : ''}${formatRatio(x, 2)} ATR`
}

export function scatterLayout(points: ScreenerOverviewPoint[], width: number, height: number, labelsPerSide = 4, pad: ScatterPad = SCATTER_PAD): ScatterLayout {
  const plot = { left: pad.left, right: width - pad.right, top: pad.top, bottom: height - pad.bottom }
  const span = moveDomain(points)
  const xOf = (x: number) => plot.left + ((x + span) / (2 * span)) * (plot.right - plot.left)
  const yOf = (y: number) => plot.bottom - ((y + 100) / 200) * (plot.bottom - plot.top)

  const plotted = points.filter((p) => typeof p.x === 'number' && Number.isFinite(p.x) && typeof p.y === 'number' && Number.isFinite(p.y))
  const strongest = (sign: 1 | -1) =>
    plotted
      .filter((p) => Math.sign(p.y as number) === sign)
      .sort((a, b) => Math.abs(b.y as number) - Math.abs(a.y as number) || a.symbol.localeCompare(b.symbol))
      .slice(0, labelsPerSide)
      .map((p) => p.symbol)
  const labelled = new Set([...strongest(1), ...strongest(-1)])

  const dots = plotted.map((p) => {
    const y = p.y as number
    const cx = xOf(p.x as number)
    return {
      symbol: p.symbol,
      sector: p.sector,
      cx,
      cy: yOf(y),
      r: 3 + Math.min(Math.max(p.rvol ?? 1, 0), 3),
      tone: y > 0 ? ('bull' as const) : y < 0 ? ('bear' as const) : ('chop' as const),
      labelled: labelled.has(p.symbol),
      labelSide: cx > plot.right - LABEL_ROOM ? ('left' as const) : ('right' as const),
      text: `${p.symbol}: ${moveText(p.x)}, strength ${y > 0 ? '+' : ''}${Math.round(y)}${p.rvol !== null ? `, volume ${formatRatio(p.rvol, 1)}×` : ''}`,
    }
  })

  // Two names on top of each other read as neither: the stronger keeps its label, the other has its dot.
  const named = dots.filter((d) => d.labelled).sort((a, b) => Math.abs(b.cy - yOf(0)) - Math.abs(a.cy - yOf(0)))
  named.forEach((dot, i) => {
    dot.labelled = !named.slice(0, i).some((d) => d.labelled && Math.abs(d.cy - dot.cy) < LABEL_LINE && Math.abs(d.cx - dot.cx) < LABEL_ROOM)
  })

  const step = span <= 2 ? 0.5 : span <= 5 ? 1 : 2
  const xTicks: { x: number; label: string }[] = []
  for (let v = -span; v <= span + 1e-9; v += step) {
    const value = Number(v.toFixed(6))
    xTicks.push({ x: xOf(value), label: `${value > 0 ? '+' : ''}${value}` })
  }
  const yTicks = [-100, -50, 0, 50, 100].map((v) => ({ y: yOf(v), label: `${v > 0 ? '+' : ''}${v}` }))

  return {
    dots,
    notPlotted: points.filter((p) => !plotted.includes(p)).map((p) => p.symbol).sort(),
    xTicks,
    yTicks,
    zero: { x: xOf(0), y: yOf(0) },
    plot,
  }
}

/** Shares of advancers, decliners and unchanged, in whole percent; null with no stock counted. */
export function breadthShares(breadth: ScreenerOverview['breadth']): { advancers: number; decliners: number; unchanged: number; total: number } | null {
  const total = breadth.advancers + breadth.decliners + breadth.unchanged
  if (total <= 0) return null
  const pct = (n: number) => Math.round((n / total) * 1000) / 10
  return { advancers: pct(breadth.advancers), decliners: pct(breadth.decliners), unchanged: pct(breadth.unchanged), total }
}

export type SectorLine = ScreenerSectorRow & { standing: 'leading' | 'lagging' | null }

/** Sectors by median move, strongest first; one without enough data last, A to Z. */
export function sectorLines(rows: ScreenerSectorRow[], leading: string[], lagging: string[]): SectorLine[] {
  const lead = new Set(leading)
  const lag = new Set(lagging)
  return [...rows]
    .sort((a, b) => {
      if (a.median_move === null || b.median_move === null) {
        return Number(a.median_move === null) - Number(b.median_move === null) || a.sector.localeCompare(b.sector)
      }
      return b.median_move - a.median_move || a.sector.localeCompare(b.sector)
    })
    .map((row) => ({ ...row, standing: lead.has(row.sector) ? 'leading' : lag.has(row.sector) ? 'lagging' : null }))
}
