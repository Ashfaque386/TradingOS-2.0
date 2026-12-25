'use client'

import { PageHeader } from '@/components/ui/page-header'
import { TabList } from '@/components/ui/tab-list'
import { useInAddress } from '@/lib/use-in-address'
import { ConfigSetup } from './config-setup'
import { SkillsSetup } from './skills-setup'

const VIEWS = [{ id: 'skills', label: 'Skills' }, { id: 'config', label: 'Configuration' }] as const

/** What the agents may use, and the configuration they all run on. The view is in the address. */
export function SetupView() {
  const [asked, choose] = useInAddress('view')
  const view = asked === 'config' ? 'config' : 'skills'
  return (
    <div className="view">
      <PageHeader title="Setup">What the agents may use, and the configuration they all run on. One agent&apos;s own settings are on its card in Team.</PageHeader>
      <TabList label="Setup views" className="panel-tabs">
        {VIEWS.map((v) => (
          <button key={v.id} type="button" role="tab" aria-selected={view === v.id} tabIndex={view === v.id ? 0 : -1} onClick={() => choose(v.id === 'skills' ? null : v.id)}>{v.label}</button>
        ))}
      </TabList>
      {view === 'skills' ? <SkillsSetup /> : <ConfigSetup />}
    </div>
  )
}
