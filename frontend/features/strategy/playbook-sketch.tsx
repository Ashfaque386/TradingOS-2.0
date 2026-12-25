import type { PlaybookRules } from '@/lib/playbooks'

// A sketch of each setup, bought: where the price has to go, and the trade's three prices. Drawn by hand,
// so it shows the idea and never passes for a chart of a real day.

type Candle = [x: number, open: number, close: number, high: number, low: number]
interface Sketch {
  words: string
  candles: Candle[]
  /** The candle that makes the trade. */
  entryAt: number
  entry: number
  stop: number
  target: number
  zone?: { x: number; width: number; y: number; height: number; name: string }
  level?: { y: number; name: string }
}

const SKETCHES: Record<PlaybookRules['id'], Sketch> = {
  orb: {
    words: 'The price closes above the opening range. The stop is the middle of the range, the target above.',
    candles: [[22, 118, 104, 98, 126], [38, 104, 112, 92, 116], [54, 112, 100, 95, 128], [70, 100, 107, 96, 112], [86, 107, 98, 94, 110], [102, 98, 82, 78, 101], [118, 82, 73, 69, 88], [134, 73, 79, 70, 84], [150, 79, 62, 58, 81], [166, 62, 53, 49, 66], [182, 53, 57, 50, 62], [198, 57, 41, 37, 60], [214, 41, 27, 24, 44]],
    entryAt: 5,
    entry: 82,
    stop: 110,
    target: 26,
    zone: { x: 14, width: 48, y: 92, height: 36, name: 'Opening range' },
  },
  ob_retest: {
    words: 'The price falls back into a fresh order block and closes there. The stop is just below the block, the target above.',
    candles: [[22, 88, 100, 84, 104], [38, 104, 124, 101, 127], [54, 122, 96, 92, 124], [70, 96, 74, 70, 98], [86, 74, 62, 58, 78], [102, 62, 71, 59, 75], [118, 71, 86, 68, 90], [134, 86, 100, 83, 104], [150, 100, 111, 97, 117], [166, 111, 96, 92, 113], [182, 96, 88, 84, 99], [198, 88, 78, 74, 91], [214, 78, 70, 66, 81]],
    entryAt: 8,
    entry: 111,
    stop: 133,
    target: 68,
    zone: { x: 30, width: 128, y: 104, height: 22, name: 'Order block' },
  },
  sweep_reversal: {
    words: 'The price pokes below a level and closes back above it. The stop is just below the poke, the target above.',
    candles: [[22, 74, 90, 70, 94], [38, 90, 103, 86, 109], [54, 103, 90, 86, 106], [70, 90, 80, 76, 94], [86, 80, 96, 77, 99], [102, 96, 104, 92, 109], [118, 104, 97, 93, 107], [134, 97, 118, 94, 134], [150, 118, 101, 97, 121], [166, 101, 86, 82, 104], [182, 86, 72, 68, 89], [198, 72, 60, 56, 76], [214, 60, 36, 32, 63]],
    entryAt: 8,
    entry: 101,
    stop: 138,
    target: 34,
    level: { y: 110, name: 'Level' },
  },
}

export function PlaybookSketch({ id }: { id: PlaybookRules['id'] }) {
  const s = SKETCHES[id]
  const from = s.candles[s.entryAt][0]
  return (
    <svg className="sketch" viewBox="0 0 310 158" role="img" aria-label={`Sketch: ${s.words}`}>
      {s.zone && (
        <>
          <rect className="sketch-zone" x={s.zone.x} y={s.zone.y} width={s.zone.width} height={s.zone.height} rx={3} />
          <text className="sketch-name" x={s.zone.x} y={s.zone.y + s.zone.height + 17}>{s.zone.name}</text>
        </>
      )}
      {s.level && (
        <>
          <line className="sketch-level" x1={14} x2={158} y1={s.level.y} y2={s.level.y} />
          <text className="sketch-name" x={14} y={s.level.y + 18}>{s.level.name}</text>
        </>
      )}
      {(['target', 'entry', 'stop'] as const).map((at) => (
        <g key={at} className={`sketch-${at}`}>
          <line x1={from} x2={246} y1={s[at]} y2={s[at]} />
          <text x={252} y={s[at] + 5}>{at === 'entry' ? 'Buy' : at === 'stop' ? 'Stop' : 'Target'}</text>
        </g>
      ))}
      {s.candles.map(([x, open, close, high, low], i) => (
        <g key={x} className={i === s.entryAt ? 'sketch-candle sketch-pick' : 'sketch-candle'} data-rose={close < open || undefined}>
          <line x1={x} x2={x} y1={high} y2={low} />
          <rect x={x - 4.5} y={Math.min(open, close)} width={9} height={Math.max(2, Math.abs(close - open))} rx={1.5} />
        </g>
      ))}
    </svg>
  )
}
