#!/usr/bin/env node
// Light mode for the whole console (Screener gaps plan, P4), generated from styles/globals.css.
//
// The console's own styles were written for a dark background: some 1,400 literal colours in
// styles/globals.css (light text, dark translucent panels, white hairlines). The Light palette's tokens
// cannot reach them. This script reads every rule that sets a literal colour and writes a copy scoped to
// `[data-palette='light']` into styles/light-palette.generated.css, each colour converted by what it paints:
//
// - text (color, fill, caret, gradient text): darkened in its own hue (OKLCH) until it reads at 7:1 on
//   white, and made opaque (dark mode dims text with transparency, which light mode cannot afford),
//   unless it is already that dark, or sits on a fill that stays bright in the same rule (the white label
//   of a cyan button stays white);
// - surfaces (background): a dark panel, or a translucent mid-dark wash, becomes a near-white one of the
//   same hue and opacity; accent fills and light tints (a cyan bar, a 10% cyan wash) are kept;
// - lines (border, outline, stroke): neutral lines flip lightness (a white hairline becomes a dark one),
//   coloured ones are darkened like text so they still read;
// - shadows: black shadows are softened, coloured glows kept.
//
// globals.css is never changed, so the dark palettes cannot change. The copies carry one more attribute
// in their selector, so they win over the originals only when the Light palette is on, and they stay in
// the same cascade layer, so Tailwind utilities still win over both as before. e2e/contrast.spec.ts
// measures the result on every page; e2e/theme-logic.spec.ts fails when this file is stale.
//
// From frontend/:
//   node scripts/build-light-palette.mjs          # write styles/light-palette.generated.css
//   node scripts/build-light-palette.mjs --check  # exit 1 if the file is out of date

import { readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import postcss from 'postcss'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const SOURCE = path.join(root, 'styles/globals.css')
const TARGET = path.join(root, 'styles/light-palette.generated.css')
const SCOPE = "[data-palette='light']"

// ---- colour maths: sRGB <-> OKLab (Björn Ottosson, 2020) ----

const toLinear = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
const toGamma = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055)

function rgbToOklab({ r, g, b }) {
  const [lr, lg, lb] = [r, g, b].map((v) => toLinear(v / 255))
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb)
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb)
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb)
  return {
    L: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    a: 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    b: 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  }
}

function oklabToRgbRaw({ L, a, b }) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map(toGamma)
}

const inGamut = (rgb) => rgb.every((c) => c >= -0.0005 && c <= 1.0005)

/** OKLCH (L, C, h) to sRGB, reducing chroma until it fits. */
function lchToRgb(L, C, h) {
  let c = C
  for (let i = 0; i < 40; i++) {
    const rgb = oklabToRgbRaw({ L, a: c * Math.cos(h), b: c * Math.sin(h) })
    if (inGamut(rgb) || c < 1e-4) {
      const [r, g, b] = rgb.map((v) => Math.round(Math.min(1, Math.max(0, v)) * 255))
      return { r, g, b }
    }
    c *= 0.9
  }
  return { r: 0, g: 0, b: 0 }
}

const lch = (rgb) => {
  const { L, a, b } = rgbToOklab(rgb)
  return { L, C: Math.hypot(a, b), h: Math.atan2(b, a) }
}

const luminance = ({ r, g, b }) =>
  0.2126 * toLinear(r / 255) + 0.7152 * toLinear(g / 255) + 0.0722 * toLinear(b / 255)
const contrastOnWhite = (rgb) => 1.05 / (luminance(rgb) + 0.05)

// ---- parsing and printing colours ----

const COLOUR = /#[0-9a-fA-F]{3,8}\b|rgba?\([^()]*\)|\b(?:white|black)\b/g

function parse(text) {
  const t = text.toLowerCase().replace(/\s+/g, '')
  if (t === 'white') return { r: 255, g: 255, b: 255, alpha: 1 }
  if (t === 'black') return { r: 0, g: 0, b: 0, alpha: 1 }
  let m = /^#([0-9a-f]{3,8})$/.exec(t)
  if (m) {
    let d = m[1]
    if (d.length === 3 || d.length === 4) d = [...d].map((x) => x + x).join('')
    return {
      r: parseInt(d.slice(0, 2), 16),
      g: parseInt(d.slice(2, 4), 16),
      b: parseInt(d.slice(4, 6), 16),
      alpha: d.length === 8 ? parseInt(d.slice(6, 8), 16) / 255 : 1,
    }
  }
  m = /^rgba?\(([\d.]+),([\d.]+),([\d.]+)(?:,([\d.]+%?))?\)$/.exec(t)
  if (m) {
    const alpha = m[4] === undefined ? 1 : m[4].endsWith('%') ? parseFloat(m[4]) / 100 : parseFloat(m[4])
    return { r: +m[1], g: +m[2], b: +m[3], alpha }
  }
  return null
}

function print({ r, g, b }, alpha) {
  if (alpha >= 1) return '#' + [r, g, b].map((v) => v.toString(16).padStart(2, '0')).join('')
  return `rgba(${r}, ${g}, ${b}, ${+alpha.toFixed(3)})`
}

// ---- the conversions ----

// 7:1 on white leaves room for the tinted chips and washes text often sits on (4.5:1 is the floor).
const INK_ON_WHITE = 7

/** Text: its own hue, dark enough to read on white. */
function ink(c) {
  if (contrastOnWhite(c) >= INK_ON_WHITE) return c
  const { L, C, h } = lch(c)
  for (let l = Math.min(L, 0.7); l > 0; l -= 0.01) {
    const out = lchToRgb(l, Math.min(C, 0.2), h)
    if (contrastOnWhite(out) >= INK_ON_WHITE) return out
  }
  return { r: 15, g: 23, b: 42 }
}

/** A surface: a dark panel becomes a near-white one, and so does a mid-dark wash (a 50% rose banner),
 * which over a light page would land mid-grey under dark text. Accent fills and light tints are kept. */
function surface(c, alpha) {
  const { L, C, h } = lch(c)
  if (L >= 0.6 || (L >= 0.45 && alpha > 0.6)) return c
  return lchToRgb(0.985 - 0.25 * Math.min(L, 0.5), C * 0.35, h)
}

/** A line: neutral ones flip lightness; coloured ones read like text. */
function line(c) {
  const { L, C, h } = lch(c)
  if (C > 0.06) return ink(c)
  return lchToRgb(Math.max(0, Math.min(1, 1.02 - L)), C, h)
}

const KIND = (prop) =>
  ['color', 'fill', 'caret-color', '-webkit-text-fill-color', 'text-decoration-color', 'accent-color'].includes(prop)
    ? 'ink'
    : prop.startsWith('background')
      ? 'surface'
      : prop.startsWith('border') || prop.startsWith('outline') || prop === 'stroke' || prop === 'column-rule'
        ? 'line'
        : prop.includes('shadow')
          ? 'shadow'
          : null

/** A fill that stays bright in light mode (a button, a bar: every colour in it solid and mid or light).
 * Text on it keeps its colour. A gradient with a dark stop does not count: that stop turns light. */
function hasBrightFill(rule) {
  const colours = []
  rule.walkDecls(/^background/, (d) => {
    for (const m of d.value.match(COLOUR) ?? []) {
      const c = parse(m)
      if (c) colours.push(c)
    }
  })
  return colours.length > 0 && colours.every((c) => c.alpha >= 0.75 && lch(c).L >= 0.45)
}

function convert(value, kind) {
  return value.replace(COLOUR, (m) => {
    const c = parse(m)
    if (!c) return m
    const rgb = { r: c.r, g: c.g, b: c.b }
    if (kind === 'ink') return print(ink(rgb), 1)
    if (kind === 'surface') return print(surface(rgb, c.alpha), c.alpha)
    if (kind === 'line') return print(line(rgb), Math.min(1, c.alpha * (lch(rgb).C > 0.06 ? 1 : 1.4)))
    if (kind === 'shadow') {
      const { L } = lch(rgb)
      return L < 0.3 ? print(rgb, c.alpha * 0.35) : L > 0.9 ? print({ r: 15, g: 23, b: 42 }, c.alpha) : m
    }
    return m
  })
}

// ---- selectors ----

function scoped(selector) {
  const s = selector.trim()
  if (/^(:root|html)\b/.test(s)) return s.replace(/^(:root|html)/, `html${SCOPE}`)
  return `${SCOPE} ${s}`
}

// ---- the walk ----

/** Light values for root tokens the Light palette in globals.css does not set (dark values otherwise). */
const TOKENS = {
  '--popover': '#ffffff',
  '--popover-foreground': '#1f2937',
  '--secondary': '#e2e8f0',
  '--secondary-foreground': '#1f2937',
  '--primary': '#0369a1',
  '--primary-foreground': '#ffffff',
  '--accent': '#0e7490',
  '--accent-foreground': '#ffffff',
  '--destructive': '#b91c1c',
  '--border': 'rgba(15, 23, 42, 0.14)',
  '--input': 'rgba(15, 23, 42, 0.16)',
  '--ring': '#0369a1',
  '--glass-bg': 'rgba(255, 255, 255, 0.82)',
  '--glass-border': 'rgba(15, 23, 42, 0.12)',
}

// Tailwind's own colours, for the utilities in the components (text-cyan-300, border-white/10, ...).
// They were picked for dark backgrounds, so in light mode the light shades point at darker ones of the
// same hue; white (hairlines and tints: border-white/10, bg-white/5, the few text-white headings) points
// at near-black, and black (bg-black/20 behind tables and fields) at white. Shades 600-950 are left
// alone: on light they are already dark.
const HUES = ['slate', 'gray', 'zinc', 'neutral', 'stone', 'red', 'orange', 'amber', 'yellow', 'lime', 'green',
  'emerald', 'teal', 'cyan', 'sky', 'blue', 'indigo', 'violet', 'purple', 'fuchsia', 'pink', 'rose']
const SHADE_FOR = { 50: 900, 100: 900, 200: 800, 300: 800, 400: 700, 500: 700 }

function tailwindRemap() {
  const nodes = [
    postcss.decl({ prop: '--color-white', value: '#0f172a' }),
    postcss.decl({ prop: '--color-black', value: '#ffffff' }),
  ]
  for (const hue of HUES) {
    for (const [from, to] of Object.entries(SHADE_FOR)) {
      nodes.push(postcss.decl({ prop: `--color-${hue}-${from}`, value: `var(--color-${hue}-${to})` }))
    }
  }
  return postcss.rule({ selector: SCOPE, nodes })
}

export function build(css) {
  const source = postcss.parse(css)
  const out = postcss.root()
  const layer = postcss.atRule({ name: 'layer', params: 'base' })
  out.append(layer)
  // Every --ink-* and --chart-* token in globals.css's :root colours text or a chart series set inline
  // by a component: converted like text.
  const inks = {}
  source.walkRules(/^\s*:root\s*$/, (rule) => {
    rule.walkDecls(/^--(ink|chart)-/, (d) => {
      inks[d.prop] = convert(d.value, 'ink')
    })
  })
  // html[...]: more specific than globals.css's own :root, which comes later in the same layer.
  const tokens = { ...TOKENS, ...inks }
  layer.append(postcss.rule({ selector: `html${SCOPE}`, nodes: Object.entries(tokens).map(([prop, value]) => postcss.decl({ prop, value })) }))
  layer.append(tailwindRemap())

  source.walkRules((rule) => {
    // Palette blocks, keyframe steps and the token block are not copied.
    if (rule.selector.includes('data-palette') || rule.parent?.type === 'atrule' && /keyframes$/.test(rule.parent.name)) return
    if (/^\s*:root\s*$/.test(rule.selector)) return
    const clipsText = rule.some((n) => n.type === 'decl' && /background-clip$/.test(n.prop) && n.value.includes('text'))
    const keepInk = hasBrightFill(rule)
    const decls = []
    rule.each((node) => {
      if (node.type !== 'decl' || node.prop.startsWith('--')) return
      if (!(node.value.match(COLOUR) ?? []).length) return
      let kind = KIND(node.prop)
      if (kind === 'surface' && clipsText) kind = 'ink'
      if (kind === 'ink' && keepInk) return
      if (!kind) return
      const value = convert(node.value, kind)
      if (value !== node.value) decls.push(postcss.decl({ prop: node.prop, value, important: node.important }))
    })
    if (decls.length === 0) return
    const copy = postcss.rule({ selectors: rule.selectors.map(scoped), nodes: decls })
    // Keep the at-rules around it (@media, @supports), outside the layer this file adds.
    let target = layer
    const wrappers = []
    for (let p = rule.parent; p && p.type === 'atrule'; p = p.parent) {
      if (p.name === 'layer') continue
      wrappers.unshift(p)
    }
    for (const w of wrappers) {
      const at = postcss.atRule({ name: w.name, params: w.params })
      target.append(at)
      target = at
    }
    target.append(copy)
  })

  const header =
    '/* Generated by scripts/build-light-palette.mjs from styles/globals.css: light-mode copies of every rule\n' +
    '   that sets a literal colour. Do not edit; change globals.css and run the script. */\n'
  return header + out.toString() + '\n'
}

const generated = build(readFileSync(SOURCE, 'utf8'))
if (process.argv.includes('--check')) {
  let current = ''
  try {
    current = readFileSync(TARGET, 'utf8')
  } catch {
    // missing counts as stale
  }
  if (current !== generated) {
    console.error('styles/light-palette.generated.css is out of date: run node scripts/build-light-palette.mjs')
    process.exit(1)
  }
} else {
  writeFileSync(TARGET, generated)
  console.log(`wrote ${path.relative(root, TARGET)}`)
}
