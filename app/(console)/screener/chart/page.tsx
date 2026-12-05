import { ScreenerNotBuilt } from '@/components/screener/screener-frame'

export default function OrderBlockChartPage() {
  return (
    <ScreenerNotBuilt>
      <p>
        The chart is not built yet. It will draw one stock&apos;s minute candles from the connected broker,
        with its order blocks, liquidity levels, support and resistance marked where they formed.
      </p>
    </ScreenerNotBuilt>
  )
}
