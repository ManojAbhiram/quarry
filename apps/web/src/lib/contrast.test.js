import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { contrastRatio } from './contrast'
import { PALETTES, paletteVars } from '../config/palettes'

const AA = 4.5
const DARK_SURFACE = '#142036'
const themeCss = readFileSync('src/index.css', 'utf8')
const channels = (value) => value.split(' ').map(Number)

function colorTokens(selector) {
  const block = themeCss.split(`${selector} {`)[1].split('}')[0]
  return Object.fromEntries(Array.from(block.matchAll(/(--c-[a-z-]+): ([\d ]+);/g), ([, key, value]) => [key, value]))
}

describe('contrastRatio', () => {
  it('is 21 for black on white and 1 for identical colours', () => {
    expect(contrastRatio('#ffffff', '#000000')).toBeCloseTo(21, 1)
    expect(contrastRatio('#336699', '#336699')).toBeCloseTo(1, 5)
  })

  it('reads the grey that is just under AA (#777 on white is 4.48)', () => {
    const ratio = contrastRatio('#777777', '#ffffff')
    expect(ratio).toBeGreaterThan(4.4)
    expect(ratio).toBeLessThan(AA)
  })

  it('accepts the "r g b" triplets the palette variables use', () => {
    expect(contrastRatio('255 255 255', '0 0 0')).toBeCloseTo(21, 1)
  })
})

describe('every shipped palette is readable (WCAG AA, 4.5:1)', () => {
  it.each(PALETTES.map((p) => [p.id]))('%s: white text on its button shade and its 400 text on a dark surface', (id) => {
    const vars = paletteVars(id)
    // Buttons use the palette's own --p-btn shade (600, or 700 where 600 is too light for white text).
    expect(contrastRatio('#ffffff', vars['--p-btn'])).toBeGreaterThanOrEqual(AA)
    expect(contrastRatio(vars['--p-400'], DARK_SURFACE)).toBeGreaterThanOrEqual(AA)
  })

  it.each(PALETTES.map((p) => [p.id]))('%s: logo shades are readable on all light and dark UI surfaces', (id) => {
    const vars = paletteVars(id)
    for (const surface of ['#f6f8fa', '#ffffff', '#f1f4f7']) {
      expect(contrastRatio(vars['--p-700'], surface)).toBeGreaterThanOrEqual(AA)
    }
    for (const surface of ['#0d1626', DARK_SURFACE, '#101c31']) {
      expect(contrastRatio(vars['--p-300'], surface)).toBeGreaterThanOrEqual(AA)
    }
  })

  it('has a hover shade that is at least as dark as the button shade', () => {
    for (const { id } of PALETTES) {
      const vars = paletteVars(id)
      expect(contrastRatio('#ffffff', vars['--p-btn-hover'])).toBeGreaterThanOrEqual(contrastRatio('#ffffff', vars['--p-btn']))
    }
  })

  it.each(PALETTES.map((p) => [p.id]))('%s: status and shared badges meet AA in both themes', (id) => {
    const vars = paletteVars(id)
    expect(contrastRatio(vars['--p-800'], vars['--p-50'])).toBeGreaterThanOrEqual(AA)
    const dark = colorTokens('.dark')
    for (const surface of [dark['--c-app'], dark['--c-surface'], dark['--c-head']]) {
      const background = channels(vars['--p-950']).map((value, index) => value * 0.6 + channels(surface)[index] * 0.4)
      expect(contrastRatio(vars['--p-300'], background.join(' '))).toBeGreaterThanOrEqual(AA)
    }
  })

  it.each([':root', '.dark'])('%s: semantic status text and muted text meet AA', (selector) => {
    const vars = colorTokens(selector)
    for (const tone of ['ok', 'warn', 'bad']) {
      expect(contrastRatio(vars[`--c-${tone}`], vars[`--c-${tone}-soft`])).toBeGreaterThanOrEqual(AA)
    }
    expect(contrastRatio(vars['--c-muted'], vars['--c-head'])).toBeGreaterThanOrEqual(AA)
  })

  it('ships all seven palettes', () => {
    expect(PALETTES.map((p) => p.id)).toEqual(['quarry', 'midnight', 'amethyst', 'emerald', 'sunset', 'rose', 'graphite'])
  })
})
