import { ScreenerNotBuilt } from '@/components/screener/screener-frame'

export default function MarketOverviewPage() {
  return (
    <ScreenerNotBuilt>
      <p>
        The overview is not built yet. It needs the F&amp;O stock list and each stock&apos;s sector, which
        the app does not hold today; both will come from published broker and NSE files, never guessed.
      </p>
    </ScreenerNotBuilt>
  )
}
