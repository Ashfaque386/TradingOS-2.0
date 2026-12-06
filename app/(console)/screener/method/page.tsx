import { Markdown } from '@/components/ui/markdown'
import method from '@/lib/screener-method.generated.json'

// docs/screener-method.md, copied into the frontend's own sources by scripts/export-screener-method.mjs
// (the frontend image is built without docs/); e2e/screener-logic.spec.ts fails when they differ.
export default function MethodPage() {
  return (
    <section className="screener-card" aria-label="Method">
      <Markdown source={method.markdown} className="screener-doc" firstHeading={2} />
    </section>
  )
}
