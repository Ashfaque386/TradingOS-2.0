import Link from 'next/link'
import { PageHeader } from '@/components/ui/page-header'
import { SearchButton } from '@/components/shell/search-button'

export default function NotFound() {
  return (
    <div className="view">
      <PageHeader title="There is no such page">The address may be mistyped, or the page may have a new name. Search finds every page, stock and setting.</PageHeader>
      <div className="panel-actions">
        <SearchButton />
        <Link className="btn" href="/">Go to Today</Link>
      </div>
    </div>
  )
}
