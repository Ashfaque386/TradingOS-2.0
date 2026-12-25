'use client'

import { useSearchParams } from 'next/navigation'
import { useEffect, useState } from 'react'
import { PageHeader } from '@/components/ui/page-header'
import { TabList } from '@/components/ui/tab-list'
import { type DataTab, type DataView, viewFromQuery, viewToQuery } from '@/lib/analysis-view'
import { istDate } from '@/lib/dates'
import { BrokerCheck } from './broker-check'
import { DataLake } from './data-lake'
import { Freshness } from './freshness'
import { HolidayCalendar } from './holidays'
import { MacroDates } from './macro'
import { Providers } from './providers'

const TABS: { id: DataTab; label: string }[] = [
  { id: 'datalake', label: 'Downloads' },
  { id: 'freshness', label: 'One stock’s data' },
  { id: 'providers', label: 'Connections' },
  { id: 'holidays', label: 'Holidays' },
  { id: 'macro', label: 'Economic calendar' },
  { id: 'brokers', label: 'Broker check' },
]

/** Whether the prices and dates everything else is worked out from are complete and up to date. */
export function DataPage() {
  const thisYear = istDate(new Date()).year
  const search = useSearchParams()
  const [view, setView] = useState<DataView>(() => viewFromQuery(search.toString(), thisYear))

  // The address follows the view, so a reload or a shared link opens the same one.
  useEffect(() => {
    window.history.replaceState(null, '', `${window.location.pathname}${viewToQuery(view, thisYear)}`)
  }, [view, thisYear])

  return (
    <div className="view">
      <PageHeader title="Data">Whether the prices, dates and connections everything else relies on are complete and up to date.</PageHeader>
      <TabList label="Data views" className="panel-tabs">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={view.tab === t.id} tabIndex={view.tab === t.id ? 0 : -1} onClick={() => setView((v) => ({ ...v, tab: t.id }))}>
            {t.label}
          </button>
        ))}
      </TabList>
      {view.tab === 'datalake' && <DataLake />}
      {view.tab === 'freshness' && <Freshness symbol={view.symbol} onSymbol={(symbol) => setView((v) => ({ ...v, symbol }))} />}
      {view.tab === 'providers' && <Providers />}
      {view.tab === 'holidays' && <HolidayCalendar year={view.year} onYear={(year) => setView((v) => ({ ...v, year }))} />}
      {view.tab === 'macro' && <MacroDates />}
      {view.tab === 'brokers' && <BrokerCheck />}
    </div>
  )
}
