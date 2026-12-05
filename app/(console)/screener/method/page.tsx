import { ScreenerNotBuilt } from '@/components/screener/screener-frame'

export default function ScreenerMethodPage() {
  return (
    <ScreenerNotBuilt>
      <p>
        This page will explain every formula the Screener uses once it is built: how order blocks,
        liquidity levels, support and resistance are found, how the strength score is worked out, when a
        stock is left off the board and why, and the brokers&apos; limits on how fresh the data can be.
      </p>
      <p>The design is written up in the repository, in docs/orderblock-analysis.md.</p>
    </ScreenerNotBuilt>
  )
}
