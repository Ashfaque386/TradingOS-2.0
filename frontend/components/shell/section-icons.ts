import { Activity, ArrowLeftRight, Bot, ChartCandlestick, FlaskConical, SlidersHorizontal, Sunrise, type LucideIcon } from 'lucide-react'
import type { SectionId } from '@/lib/nav'

export const SECTION_ICONS: Record<SectionId, LucideIcon> = {
  today: Sunrise,
  trades: ArrowLeftRight,
  markets: ChartCandlestick,
  strategy: FlaskConical,
  agents: Bot,
  system: Activity,
  settings: SlidersHorizontal,
}
