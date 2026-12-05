import { ScreenerFrame } from '@/components/screener/screener-frame'

// Every Screener view shares one frame (title, the section's navigation, the not-advice notice).
export default function ScreenerLayout({ children }: { children: React.ReactNode }) {
  return <ScreenerFrame>{children}</ScreenerFrame>
}
