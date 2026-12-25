// A small Markdown reader for the documents this console shows: the investor reports the server
// writes (headings, bullet lists, **bold**), and any note that follows the same conventions. It turns
// text into plain blocks, and the component draws those as elements, so nothing is ever put in a page
// as HTML and a line of commentary cannot inject anything. What it does not know (links, images,
// HTML) stays as the text it was written as, readable but not active. Pipe tables (a header row, a
// `|---|` row, then body rows) become table blocks, cell text read like any other line.

export type Inline = { kind: 'text' | 'bold' | 'italic' | 'code'; text: string }

export type MdBlock =
  | { kind: 'heading'; level: 1 | 2 | 3 | 4; inline: Inline[] }
  | { kind: 'list'; ordered: boolean; items: Inline[][] }
  | { kind: 'paragraph'; inline: Inline[] }
  | { kind: 'rule' }
  | { kind: 'table'; header: Inline[][]; rows: Inline[][][] }

// **bold**, `code`, *italic*. Underscores are left alone: they are in names (max_drawdown_pct), not emphasis.
const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/

export function parseInline(text: string): Inline[] {
  const out: Inline[] = []
  for (const piece of text.split(INLINE)) {
    if (piece === '') continue
    if (piece.startsWith('**') && piece.endsWith('**') && piece.length > 4) out.push({ kind: 'bold', text: piece.slice(2, -2) })
    else if (piece.startsWith('`') && piece.endsWith('`') && piece.length > 2) out.push({ kind: 'code', text: piece.slice(1, -1) })
    else if (piece.startsWith('*') && piece.endsWith('*') && piece.length > 2) out.push({ kind: 'italic', text: piece.slice(1, -1) })
    else out.push({ kind: 'text', text: piece })
  }
  return out
}

const HEADING = /^(#{1,6})\s+(.*\S)\s*$/
const BULLET = /^\s*[-*+]\s+(.*)$/
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/
const TABLE_ROW = /^\s*\|.*\|\s*$/
const TABLE_DIVIDER = /^\s*\|(\s*:?-{3,}:?\s*\|)+\s*$/

/** A table row's cells. A `|` inside a `code span` or written `\|` is text, not a divider. */
export function tableCells(line: string): string[] {
  const body = line.trim().replace(/^\|/, '').replace(/\|$/, '')
  const cells: string[] = []
  let cell = ''
  let inCode = false
  for (let i = 0; i < body.length; i++) {
    const ch = body[i]
    if (ch === '\\' && body[i + 1] === '|') {
      cell += '|'
      i++
    } else if (ch === '`') {
      inCode = !inCode
      cell += ch
    } else if (ch === '|' && !inCode) {
      cells.push(cell.trim())
      cell = ''
    } else cell += ch
  }
  cells.push(cell.trim())
  return cells
}

/** `keepLines`: a line break inside a paragraph stays one, as in a chat message; a document's lines run on. */
export function parseMarkdown(source: string, keepLines = false): MdBlock[] {
  const blocks: MdBlock[] = []
  let paragraph: string[] = []
  let list: { ordered: boolean; items: string[] } | null = null

  const flushParagraph = () => {
    const texts = keepLines || paragraph.length === 0 ? paragraph : [paragraph.join(' ')]
    for (const text of texts) blocks.push({ kind: 'paragraph', inline: parseInline(text) })
    paragraph = []
  }
  const flushList = () => {
    if (list) blocks.push({ kind: 'list', ordered: list.ordered, items: list.items.map(parseInline) })
    list = null
  }
  const flush = () => {
    flushParagraph()
    flushList()
  }

  const lines = source.replace(/\r\n?/g, '\n').split('\n')
  for (let at = 0; at < lines.length; at++) {
    const line = lines[at]
    if (TABLE_ROW.test(line) && TABLE_DIVIDER.test(lines[at + 1] ?? '')) {
      flush()
      const header = tableCells(line)
      const rows: Inline[][][] = []
      at += 2
      while (at < lines.length && TABLE_ROW.test(lines[at])) {
        const cells = tableCells(lines[at])
        rows.push(header.map((_, i) => parseInline(cells[i] ?? '')))
        at++
      }
      at--
      blocks.push({ kind: 'table', header: header.map(parseInline), rows })
      continue
    }
    if (line.trim() === '') {
      flush()
      continue
    }
    const rule = RULE.test(line)
    const heading = HEADING.exec(line)
    // A rule of dashes would also read as an empty bullet: it is checked first.
    if (rule) {
      flush()
      blocks.push({ kind: 'rule' })
      continue
    }
    if (heading) {
      flush()
      blocks.push({ kind: 'heading', level: Math.min(heading[1].length, 4) as 1 | 2 | 3 | 4, inline: parseInline(heading[2]) })
      continue
    }
    const bullet = BULLET.exec(line)
    const numbered = bullet ? null : NUMBERED.exec(line)
    const item = bullet ?? numbered
    if (item) {
      flushParagraph()
      const ordered = numbered !== null
      if (list && list.ordered !== ordered) flushList()
      if (!list) list = { ordered, items: [] }
      list.items.push(item[1])
      continue
    }
    // An indented line under a bullet continues that bullet; anything else is a paragraph line.
    if (list && /^\s+\S/.test(line)) {
      list.items[list.items.length - 1] += ` ${line.trim()}`
      continue
    }
    flushList()
    paragraph.push(line.trim())
  }
  flush()
  return blocks
}

/** The file a report is saved as: `investor-report-2026-10-19-to-2026-10-25-weekly.md`. */
export function reportFilename(report: { period_start: string; period_end: string; cadence: string }): string {
  return `investor-report-${report.period_start}-to-${report.period_end}-${report.cadence}.md`
}
