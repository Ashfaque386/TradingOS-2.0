// WCAG 2.1 contrast, worked out from the colour values themselves (relative luminance of sRGB,
// https://www.w3.org/TR/WCAG21/#dfn-relative-luminance and #dfn-contrast-ratio). Used by the
// colour-token test so a new token's contrast is measured, not eyeballed.

export type Rgb = { r: number; g: number; b: number }
export type Rgba = Rgb & { a: number }

/** `#rgb`, `#rrggbb` or `rgb(a)(r, g, b[, a])`; null for anything else (a `var()`, a name). */
export function parseColor(value: string): Rgba | null {
  const text = value.trim().toLowerCase()
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/.exec(text)
  if (hex) {
    const digits = hex[1].length === 3 ? hex[1].split('').map((d) => d + d).join('') : hex[1]
    return {
      r: parseInt(digits.slice(0, 2), 16),
      g: parseInt(digits.slice(2, 4), 16),
      b: parseInt(digits.slice(4, 6), 16),
      a: 1,
    }
  }
  const fn = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/.exec(text)
  if (fn) {
    const [r, g, b] = [fn[1], fn[2], fn[3]].map(Number)
    const a = fn[4] === undefined ? 1 : Number(fn[4])
    if ([r, g, b].some((c) => c > 255) || a > 1) return null
    return { r, g, b, a }
  }
  return null
}

/** A translucent colour painted over an opaque one: what the eye actually sees. */
export function composite(top: Rgba, bottom: Rgb): Rgb {
  const mix = (t: number, b: number) => t * top.a + b * (1 - top.a)
  return { r: mix(top.r, bottom.r), g: mix(top.g, bottom.g), b: mix(top.b, bottom.b) }
}

function channel(value: number): number {
  const c = value / 255
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}

export function relativeLuminance({ r, g, b }: Rgb): number {
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

/** The contrast ratio of two opaque colours, 1 to 21. */
export function contrastRatio(a: Rgb, b: Rgb): number {
  const [hi, lo] = [relativeLuminance(a), relativeLuminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** WCAG 2.1 AA minimums: 4.5:1 for normal text (1.4.3), 3:1 for graphics and UI parts (1.4.11). */
export const AA_TEXT = 4.5
export const AA_GRAPHICS = 3
