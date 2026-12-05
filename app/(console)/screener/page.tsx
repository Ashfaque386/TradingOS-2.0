import { ScreenerNotBuilt } from '@/components/screener/screener-frame'

export default function LiquidityBoardPage() {
  return (
    <ScreenerNotBuilt>
      <p>
        The minute-by-minute board is not built yet, so nothing is ranked here and no prices are shown.
        It will rank the F&amp;O stocks by intraday strength from the connected broker&apos;s own data,
        during market hours only.
      </p>
      <p>
        Until then the existing screener keeps running as before: once a day at 07:30 IST it checks the
        instruments the app already tracks and passes up to three candidates to the strategy agents,
        whose strategies appear under Strategies.
      </p>
    </ScreenerNotBuilt>
  )
}
