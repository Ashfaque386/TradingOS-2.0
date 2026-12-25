'use client'

import { useMemo, useState } from 'react'
import { Bar, CartesianGrid, ComposedChart, Line, LineChart, ReferenceLine, Tooltip, XAxis, YAxis } from 'recharts'
import { ChartContainer } from '@/components/ui/chart'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty } from '@/components/ui/panel'
import { getIndicators } from '@/lib/api'
import { dayMonth, dayShort, many } from '@/lib/format'
import { DEFAULT_PARAMS, type IndicatorParams, indicatorQuery, paramsOf, unfilled } from '@/lib/indicator-params'
import { useQuery } from '@/lib/use-query'
import { IndicatorForm } from '../indicator-form'

const OVERLAYS = [
  { id: 'sma', label: 'SMA' },
  { id: 'ema', label: 'EMA' },
  { id: 'bollinger', label: 'Bollinger' },
] as const
type OverlayId = (typeof OVERLAYS)[number]['id']

const TICK = { fill: 'var(--ink-2)', fontSize: 12 }
const DAYS = { dataKey: 'date', tick: TICK, axisLine: false, tickLine: false, minTickGap: 48, tickFormatter: (day: string) => dayMonth(day) }
const PRICES = { tick: TICK, axisLine: false, tickLine: false, width: 52 }
const LINE = { type: 'monotone', dot: false, connectNulls: false } as const

/** Daily indicators from the prices held in the data lake, with the periods they were worked out over. */
export function StockIndicators({ symbol }: { symbol: string }) {
  const [params, setParams] = useState<IndicatorParams>(DEFAULT_PARAMS)
  const [editing, setEditing] = useState(false)
  const [overlays, setOverlays] = useState<OverlayId[]>(['sma', 'ema'])
  const indicators = useQuery(`indicators:${symbol}:${indicatorQuery(params)}`, () => getIndicators(symbol, params))
  const series = indicators.data?.symbol === symbol ? indicators.data : null
  const shows = (id: OverlayId) => overlays.includes(id)

  const rows = useMemo(
    () =>
      (series?.dates ?? []).map((date, i) => ({
        date,
        close: series!.close[i],
        sma: series!.sma[i],
        ema: series!.ema[i],
        upper: series!.bollinger_upper[i],
        lower: series!.bollinger_lower[i],
        rsi: series!.rsi[i],
        macd: series!.macd[i],
        signal: series!.macd_signal[i],
        histogram: series!.macd_histogram[i],
      })),
    [series],
  )
  const bars = rows.length
  // What the server computed with, not what was asked for: while a new request is out they can differ.
  const used = series ? paramsOf(series) : params
  const short = bars > 0 ? unfilled(used, bars) : []

  return (
    <div className="indicators">
      <div className="indicator-tools">
        <div className="layer-toggles" role="group" aria-label="Draw over the price">
          {OVERLAYS.map((o) => (
            <button key={o.id} type="button" aria-pressed={shows(o.id)} onClick={() => setOverlays((had) => (had.includes(o.id) ? had.filter((id) => id !== o.id) : [...had, o.id]))}>
              <i className={`layer-${o.id}`} aria-hidden="true" />
              {o.label}
            </button>
          ))}
        </div>
        <button type="button" className="btn btn-small" aria-expanded={editing} onClick={() => setEditing((e) => !e)}>{editing ? 'Hide the periods' : 'Change the periods'}</button>
      </div>
      {/* Keyed by the applied periods, so Apply and Reset leave the boxes showing what was applied. */}
      {editing && <IndicatorForm key={indicatorQuery(params)} applied={params} onApply={setParams} />}
      {indicators.error && <ErrorNotice message={`Could not load indicators for ${symbol}: ${indicators.error}`} onRetry={() => void indicators.refresh()} />}
      {!series && !indicators.error && <Empty role="status">Loading…</Empty>}
      {series && bars === 0 && <Empty>No daily prices are held for {symbol} yet, so there is nothing to work indicators out from. They arrive with the evening’s download (Markets &gt; Data).</Empty>}
      {bars > 0 && (
        <>
          {short.length > 0 && (
            <p className="note warn" role="status">
              {short.map((w) => `${w.name} needs ${w.needs} bars`).join('; ')}, and {symbol} has {bars} in the last {used.lookbackDays} days, so{' '}
              {short.length === 1 ? 'it is' : 'they are'} not drawn. Lengthen the history or shorten the period.
            </p>
          )}
          <figure>
            <figcaption>
              <h3>Daily close, SMA({used.smaWindow}), EMA({used.emaSpan}), Bollinger({used.bollingerWindow}, {used.bollingerStd})</h3>
              <span>{many(bars, 'daily bar')}, {dayShort(rows[0].date)} to {dayShort(rows[bars - 1].date)}</span>
            </figcaption>
            <ChartContainer config={{ close: { label: 'Close', color: 'var(--series-1)' } }} className="h-[300px] w-full">
              <LineChart data={rows} margin={{ left: 0, right: 8, top: 12, bottom: 0 }}>
                <CartesianGrid stroke="var(--line)" vertical={false} />
                <XAxis {...DAYS} />
                <YAxis {...PRICES} domain={['auto', 'auto']} />
                <Tooltip labelFormatter={(day) => dayShort(String(day))} />
                <Line {...LINE} dataKey="close" stroke="var(--ink-2)" strokeWidth={1.5} name="Close" />
                {shows('sma') && <Line {...LINE} dataKey="sma" stroke="var(--accent)" strokeWidth={1.75} name={`SMA(${used.smaWindow})`} />}
                {shows('ema') && <Line {...LINE} dataKey="ema" stroke="var(--accent-2)" strokeWidth={1.75} name={`EMA(${used.emaSpan})`} />}
                {shows('bollinger') && <Line {...LINE} dataKey="upper" stroke="var(--warn)" strokeWidth={1.25} strokeDasharray="3 3" name="Bollinger upper" />}
                {shows('bollinger') && <Line {...LINE} dataKey="lower" stroke="var(--warn)" strokeWidth={1.25} strokeDasharray="3 3" name="Bollinger lower" />}
              </LineChart>
            </ChartContainer>
          </figure>
          <div className="cols cols-half">
            <figure>
              <figcaption>
                <h3>RSI({used.rsiPeriod})</h3>
                <span>Above 70 is stretched up, below 30 stretched down</span>
              </figcaption>
              <ChartContainer config={{ rsi: { label: 'RSI', color: 'var(--series-5)' } }} className="h-[170px] w-full">
                <LineChart data={rows} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
                  <CartesianGrid stroke="var(--line)" vertical={false} />
                  <XAxis {...DAYS} />
                  <YAxis {...PRICES} domain={[0, 100]} ticks={[0, 30, 70, 100]} />
                  <ReferenceLine y={70} stroke="var(--ink-3)" strokeDasharray="4 4" />
                  <ReferenceLine y={30} stroke="var(--ink-3)" strokeDasharray="4 4" />
                  <Tooltip labelFormatter={(day) => dayShort(String(day))} />
                  <Line {...LINE} dataKey="rsi" stroke="var(--series-5)" strokeWidth={1.5} name="RSI" />
                </LineChart>
              </ChartContainer>
            </figure>
            <figure>
              <figcaption>
                <h3>MACD({used.macdFast}, {used.macdSlow}, {used.macdSignal})</h3>
                <span>The solid line is the MACD, the broken one its signal</span>
              </figcaption>
              <ChartContainer config={{ macd: { label: 'MACD', color: 'var(--accent)' } }} className="h-[170px] w-full">
                <ComposedChart data={rows} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
                  <CartesianGrid stroke="var(--line)" vertical={false} />
                  <XAxis {...DAYS} />
                  <YAxis {...PRICES} />
                  <Tooltip labelFormatter={(day) => dayShort(String(day))} />
                  <Bar dataKey="histogram" fill="var(--ink-3)" name="Difference" />
                  <Line {...LINE} dataKey="macd" stroke="var(--accent)" strokeWidth={1.5} name="MACD" />
                  <Line {...LINE} dataKey="signal" stroke="var(--warn)" strokeWidth={1.5} strokeDasharray="4 3" name="Signal" />
                </ComposedChart>
              </ChartContainer>
            </figure>
          </div>
        </>
      )}
    </div>
  )
}
