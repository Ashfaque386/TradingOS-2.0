import type { RefusedSetups } from '@/lib/api'
import { profit, results, tone } from '@/lib/format'
import { PLAYBOOK_LABEL } from '@/lib/today'

const ENDED: Record<string, string> = { target: 'At its target', stop: 'At its stop', flat_by: 'At 3:10 PM' }

/** What each refused setup of a day would have made (backend/src/orchestrator/refused.py). */
export function RefusedList({ refused }: { refused: RefusedSetups }) {
  if (!refused.rows?.length) return null
  return (
    <details className="more">
      <summary>The refused setups, one by one</summary>
      <p className="note">Each one followed on the day’s real prices with its own stop and target, sized as if it were the only trade, after costs.</p>
      <div className="table-wrap" role="region" aria-label="What the refused setups would have made" tabIndex={0}>
        <table className="data-table">
          <thead><tr><th scope="col">Stock</th><th scope="col">Playbook</th><th scope="col">Side</th><th scope="col">Seen</th><th scope="col">Would have ended</th><th scope="col" className="num">Result</th><th scope="col" className="num">In R</th></tr></thead>
          <tbody>
            {refused.rows.map((r) => (
              <tr key={`${r.symbol}-${r.playbook}`}>
                <th scope="row">{r.symbol}</th>
                <td>{(PLAYBOOK_LABEL as Record<string, string>)[r.playbook] ?? r.playbook}</td>
                <td>{r.side === 'buy' ? 'Buy' : 'Sell'}</td>
                <td>{r.at}</td>
                <td>{ENDED[r.exit] ?? r.exit}</td>
                <td className={`num ${tone(r.net)}`}>{profit(r.net)}</td>
                <td className={`num ${tone(r.r)}`}>{results(r.r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  )
}
