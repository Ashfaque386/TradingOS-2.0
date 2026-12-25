import { Fragment, createElement, useMemo } from 'react'
import { type Inline, parseMarkdown } from '@/lib/markdown'

function Inlines({ inline }: { inline: Inline[] }) {
  return (
    <>
      {inline.map((part, i) =>
        part.kind === 'bold' ? <strong key={i}>{part.text}</strong>
        : part.kind === 'italic' ? <em key={i}>{part.text}</em>
        : part.kind === 'code' ? <code key={i}>{part.text}</code>
        : <Fragment key={i}>{part.text}</Fragment>,
      )}
    </>
  )
}

/** A document drawn from `lib/markdown.ts`. Headings start `firstHeading` levels deep, so a document's
 * own top heading sits under the page's one `h1`. */
export function Markdown({ source, firstHeading = 2, keepLines = false, className = '' }: { source: string; firstHeading?: number; keepLines?: boolean; className?: string }) {
  const blocks = useMemo(() => parseMarkdown(source, keepLines), [source, keepLines])
  return (
    <div className={`md-doc ${className}`}>
      {blocks.map((block, i) => {
        if (block.kind === 'rule') return <hr key={i} />
        if (block.kind === 'paragraph') return <p key={i}><Inlines inline={block.inline} /></p>
        if (block.kind === 'table') {
          // Scrolls sideways inside itself on a narrow screen, so it is focusable and named (WCAG 2.1.1).
          const name = `Table: ${block.header.map((cell) => cell.map((part) => part.text).join('')).join(', ')}`
          return (
            <div key={i} className="md-table" role="region" aria-label={name} tabIndex={0}>
              <table>
                <thead>
                  <tr>{block.header.map((cell, j) => <th key={j} scope="col"><Inlines inline={cell} /></th>)}</tr>
                </thead>
                <tbody>
                  {block.rows.map((row, r) => (
                    <tr key={r}>{row.map((cell, j) => <td key={j}><Inlines inline={cell} /></td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        }
        if (block.kind === 'heading') {
          const tag = `h${Math.min(block.level + firstHeading - 1, 6)}`
          return createElement(tag, { key: i }, <Inlines inline={block.inline} />)
        }
        const List = block.ordered ? 'ol' : 'ul'
        return (
          <List key={i}>
            {block.items.map((item, j) => <li key={j}><Inlines inline={item} /></li>)}
          </List>
        )
      })}
    </div>
  )
}
