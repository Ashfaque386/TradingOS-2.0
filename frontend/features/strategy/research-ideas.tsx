import { Panel } from '@/components/ui/panel'
import type { ResearchScore, ResearchStudy } from '@/lib/api'
import { daySpan, many, results, tone } from '@/lib/format'
import { ideaOutcome, variantWords } from '@/lib/research'

/** The changes the optimization agent asked to try, why, and how each did on the days it was not shown. */
export function Ideas({ study }: { study: ResearchStudy }) {
  const { ideas, ideas_note: note, ideas_shown: shown } = study.results
  if (!ideas) return null // a study from before the agent was asked
  const seen = shown ? `It was shown how the settings did from ${daySpan(shown[0], shown[1])}, and nothing after that.` : undefined
  return (
    <Panel title="What the AI asked to try" note={seen} className="ideas">
      {ideas.length === 0 ? (
        <p>{note ?? 'It asked for nothing.'}</p>
      ) : (
        <ul className="idea-list">
          {ideas.map((idea) => {
            const { word, tone: toneOf } = ideaOutcome(idea)
            return (
              <li key={`${idea.name} ${idea.why}`}>
                <div>
                  <h3>{variantWords(idea.name)}</h3>
                  {idea.why && <p>{idea.why}</p>}
                </div>
                <div className="idea-result">
                  <b className={toneOf || undefined}>{word}</b>
                  {idea.unseen && idea.current_unseen && (
                    <small>
                      <Result score={idea.unseen} /> on the days after, your settings <Result score={idea.current_unseen} />
                    </small>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </Panel>
  )
}

function Result({ score }: { score: ResearchScore }) {
  return <><span className={tone(score.avg_r) || undefined}>{results(score.avg_r)}</span> over {many(score.trades, 'trade')}</>
}
