import { ScreenerFrame } from '@/features/markets/screener-frame'

// Trades written down by hand are read beside the Screener's figures, so they carry its notice too.
export default function MyTradesLayout({ children }: { children: React.ReactNode }) {
  return <ScreenerFrame>{children}</ScreenerFrame>
}
