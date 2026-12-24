// Copies docs/screener/screener-method.md into lib/screener-method.generated.json for the Screener's Method
// page. The frontend image is built without docs/ (.dockerignore), so the page cannot read the file
// itself; e2e/screener-logic.spec.ts fails when the copy and the document differ.
// Run from frontend/: node scripts/export-screener-method.mjs
import { readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const markdown = readFileSync(path.join(root, '../docs/screener/screener-method.md'), 'utf8')
const out = { source: 'docs/screener/screener-method.md', generated_by: 'scripts/export-screener-method.mjs', markdown }
writeFileSync(path.join(root, 'lib/screener-method.generated.json'), `${JSON.stringify(out, null, 2)}\n`)
console.log('wrote lib/screener-method.generated.json')
