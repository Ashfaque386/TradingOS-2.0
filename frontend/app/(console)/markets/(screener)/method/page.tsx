import { Markdown } from '@/components/ui/markdown'
import { FeedQuality } from '@/features/markets/feed-quality'
import method from '@/lib/screener-method.generated.json'

// docs/screener/screener-method.md, copied into the frontend's own sources by scripts/export-screener-method.mjs
// (the frontend image is built without docs/); e2e/screener-logic.spec.ts fails when they differ.
export default function MethodPage() {
  return (
    <>
      <section className="panel" aria-label="Method">
        <Markdown source={method.markdown} firstHeading={2} />
      </section>
      {/* The measured side of section 1's bar_check: what each kept session's feed actually caught. */}
      <FeedQuality />
    </>
  )
}
