/**
 * The theme system.
 *
 * These are the tests that would have caught the way this is usually got wrong: a control
 * that writes a class name nothing is styled by, or a "theme" that swaps a button colour
 * and leaves the page, the cards and the borders on the previous palette.
 *
 * So the assertions read the CUSTOM PROPERTIES the browser resolves after the change, from
 * the application's own stylesheet (injected by `test-setup.ts`). A class name is not
 * evidence; `--bg` is what paints the page.
 *
 * Where a property jsdom does not implement is the point of the rule — `backdrop-filter` —
 * the assertion is on the shipped stylesheet text instead, and says so.
 */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import css from '../index.css?raw'
import { App } from '../App'
import { LoadTable } from '../components/LoadTable'
import { ThemeControl } from '../components/ThemeControl'
import { THEME_STORAGE_KEY } from '../theme/ThemeProvider'
import { shadeOf, THEMES, type Mode } from '../theme/themes'
import { area, fakeApi, load, mount } from './harness'

/** Read a token exactly as the browser would, with these attributes on the root. */
function token(name: string, mode: Mode, skin: string): string {
  const root = document.documentElement
  root.setAttribute('data-theme', mode)
  root.setAttribute('data-skin', skin)
  return getComputedStyle(root).getPropertyValue(name).trim()
}

const rootToken = (name: string): string =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim()

beforeEach(() => {
  window.localStorage.clear()
  fakeApi()
})

afterEach(() => {
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-skin')
  window.localStorage.clear()
})

describe('a theme is the whole page, not a button colour', () => {
  it('changes the tokens the page is painted from when the ground changes', async () => {
    mount(<ThemeControl />)
    // The light ground, from the stylesheet rather than from the component.
    expect(rootToken('--bg')).toBe('#ffffff')
    expect(rootToken('--surface')).toBe('#ffffff')
    expect(rootToken('--accent')).toBe('#5b6b8c')

    await userEvent.click(screen.getByLabelText('Dark'))

    expect(rootToken('--bg')).toBe('#10141b')
    expect(rootToken('--surface')).toBe('#191e27')
    // The accent moves too: a dark ground needs a lighter accent to keep its contrast.
    expect(rootToken('--accent')).toBe('#8f9fc2')
    // And the neutrals invert, which is what makes borders and muted text follow.
    expect(rootToken('--n900')).toBe('#eef1f6')
  })

  it('changes page, surface and accent together when the palette changes', async () => {
    mount(<ThemeControl />)
    await userEvent.click(screen.getByLabelText('Colour'))
    await userEvent.click(screen.getByRole('button', { name: /Paddy green/ }))

    expect(rootToken('--bg')).toBe('#f5f8f1')
    expect(rootToken('--surface')).toBe('#ffffff')
    expect(rootToken('--accent')).toBe('#2f7a3f')
    // Not just the accent: the borders and the greys are the theme's own.
    expect(rootToken('--n200')).toBe('#dce5cf')
    expect(rootToken('--text')).toBe('var(--n900)')
    expect(rootToken('--n900')).toBe('#1b2416')
  })

  it('gives all eight themes on both grounds a distinct page, surface and accent', () => {
    const seen = new Map<string, string>()
    for (const mode of ['light', 'dark'] as Mode[]) {
      for (const theme of THEMES) {
        const triple = [
          token('--bg', mode, theme.id),
          token('--surface', mode, theme.id),
          token('--accent', mode, theme.id),
        ].join(' / ')
        // Every one of the sixteen must be its own page. Two themes resolving to the same
        // three colours is a theme that does not exist as far as the operator can tell.
        expect(triple.split(' / ').every(Boolean)).toBe(true)
        expect(seen.has(triple)).toBe(false)
        seen.set(triple, `${mode} ${theme.id}`)
      }
    }
    expect(seen.size).toBe(16)
  })

  it('gives every theme its own accent on each ground', () => {
    for (const mode of ['light', 'dark'] as Mode[]) {
      const accents = THEMES.map((theme) => token('--accent', mode, theme.id))
      expect(new Set(accents).size).toBe(THEMES.length)
    }
  })

  it('derives the tinted surface from the accent, more strongly on a dark ground', () => {
    // The derivation is the reason a new palette is two lines: nothing tinted is restated
    // per theme, so no surface can be left on the previous hue.
    expect(token('--accent-subtle', 'light', 'ocean')).toBe(
      'color-mix(in srgb, var(--accent) 13%, var(--surface))',
    )
    expect(token('--accent-subtle', 'dark', 'ocean')).toBe(
      'color-mix(in srgb, var(--accent) 26%, var(--surface))',
    )
    expect(token('--ring', 'light', 'ocean')).toContain('color-mix(in srgb, var(--accent) 42%')
  })

  it('keeps the toast readable on both grounds by naming its colours', () => {
    // A toast painted with --n900 came out white on white once the neutrals inverted.
    expect(token('--toast-bg', 'light', 'graphite')).toBe('#1f2533')
    expect(token('--toast-bg', 'dark', 'graphite')).toBe('#e8ecf3')
  })
})

describe('the theme is remembered', () => {
  it('survives a reload', async () => {
    const first = mount(<ThemeControl />)
    await userEvent.click(screen.getByLabelText('Dark'))
    await userEvent.click(screen.getByLabelText('Colour'))
    await userEvent.click(screen.getByRole('button', { name: /Plum/ }))
    expect(rootToken('--accent')).toBe('#c477a8')
    first.view.unmount()

    mount(<ThemeControl />)
    expect(rootToken('--bg')).toBe('#160f15')
    expect(rootToken('--accent')).toBe('#c477a8')
  })

  it('falls back to the first theme when what was stored is not one we have', () => {
    // Writing an unknown skin to the attribute would leave the page on the bare :root
    // tokens, which looks like a broken theme rather than a missing one.
    window.localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify({ mode: 'dark', skin: 'teal' }))
    mount(<ThemeControl />)
    expect(document.documentElement.getAttribute('data-skin')).toBe('graphite')
    expect(rootToken('--bg')).toBe('#10141b')
  })
})

describe('the theme control says what is in force', () => {
  it('marks the ground that is chosen', async () => {
    mount(<ThemeControl />)
    expect(screen.getByLabelText('Light')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Dark')).toHaveAttribute('aria-pressed', 'false')
    await userEvent.click(screen.getByLabelText('Dark'))
    expect(screen.getByLabelText('Dark')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByLabelText('Light')).toHaveAttribute('aria-pressed', 'false')
  })

  it('offers all eight palettes, previewed in the ground in force, and ticks the one chosen', async () => {
    mount(<ThemeControl />)
    await userEvent.click(screen.getByLabelText('Colour'))
    expect(screen.getByText('Theme · light')).toBeInTheDocument()
    for (const theme of THEMES)
      expect(screen.getByRole('button', { name: new RegExp(theme.name) })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Graphite/ })).toHaveAttribute('aria-pressed', 'true')

    await userEvent.click(screen.getByRole('button', { name: /Clay/ }))
    // Says which theme is now in force, in words.
    expect(screen.getByRole('status')).toHaveTextContent('Clay theme')
    await userEvent.click(screen.getByLabelText('Colour'))
    expect(screen.getByRole('button', { name: /Clay/ })).toHaveAttribute('aria-pressed', 'true')
  })

  it('previews the same colours the stylesheet paints', () => {
    // The swatch list is a second copy of three colours per theme. If it drifts from the
    // stylesheet, the button shows a page the click does not produce — so it is checked
    // against the real tokens rather than trusted.
    for (const mode of ['light', 'dark'] as Mode[]) {
      for (const theme of THEMES) {
        const shade = shadeOf(theme, mode)
        expect(token('--bg', mode, theme.id)).toBe(shade.bg)
        expect(token('--surface', mode, theme.id)).toBe(shade.surface)
        expect(token('--accent', mode, theme.id)).toBe(shade.accent)
      }
    }
  })
})

describe('Glass', () => {
  it('is the one theme with translucent surfaces', () => {
    expect(token('--surface', 'light', 'glass')).toBe('rgba(255,255,255,.66)')
    expect(token('--surface', 'dark', 'glass')).toBe('rgba(255,255,255,.09)')
  })

  it('frosts the surfaces it makes translucent, and paints the page a gradient', () => {
    // Asserted against the shipped stylesheet text: jsdom implements neither
    // `backdrop-filter` nor a gradient background in `getComputedStyle`, and a see-through
    // card over an opaque page is just a faded card — so the rule's presence is the thing
    // worth pinning.
    const glass = css.slice(css.indexOf('[data-skin="glass"] body'))
    expect(glass).toContain('linear-gradient(142deg,#d9e6f6 0%,#eef1f8 44%,#e7dff3 100%)')
    for (const surface of ['.card', '.topbar', '.rail', '.modal', '.pop', '.seg'])
      expect(glass).toContain(`[data-skin="glass"] ${surface}`)
    // Anchored to a rule boundary: `-webkit-backdrop-filter:…` CONTAINS the unprefixed
    // declaration as a substring, so `toContain` passed with the unprefixed line — the one
    // every current browser actually uses — deleted.
    expect(glass).toMatch(/[;{]\s*backdrop-filter:blur\(18px\) saturate\(150%\)/)
    expect(glass).toMatch(/-webkit-backdrop-filter:blur\(18px\) saturate\(150%\)/)
  })

  it('keeps the pane\'s pills in the pane\'s own idiom, quiet one included', () => {
    // Asserted on the stylesheet because jsdom does not substitute var() into a property.
    // The quiet pill is a timestamp on the count, so it is toned like the live one rather
    // than dropped in as a light-grey chip over the picture.
    expect(css).toContain('.live .pill--off{background:rgba(255,255,255,.16);color:#fff}')
    expect(css).toContain('.live .pill--live{background:rgba(255,255,255,.22);color:#fff}')
  })

  it('blurs the pane the live figures sit on', () => {
    // The figures on the dashboard's live card sit over moving video. Without this they are
    // white text on a picture, which is unreadable exactly when it matters.
    expect(css).toMatch(/[;{]\s*backdrop-filter:blur\(14px\) saturate\(130%\)/)
    expect(css).toMatch(/-webkit-backdrop-filter:blur\(14px\) saturate\(130%\)/)
  })
})

/**
 * Two rules that exist only to undo a browser default the prototype never met.
 *
 * The prototype is a document of `<button>`s and `<span>`s; React renders the same things as
 * `<a>` (`NavLink`, `Link`), and an `<a>` brings two defaults with it that the approved
 * design does not have. Both were measured regressions, and both are one deleted declaration
 * away from returning:
 *
 * * a rail item inherits `line-height:1.5` from `body` instead of the `normal` a `<button>`
 *   gets, so a 27px item became 32px and the error accumulated down the rail — by Settings
 *   the item sat 14px below the approved design;
 * * and `a.linklike` was left out of the no-underline rule, so all 28 rows of the Loads
 *   table, the Recent loads list and "Last loads at …" were underlined.
 *
 * Asserted on RENDERED ELEMENTS through `getComputedStyle`, not on the stylesheet text.
 * jsdom resolves both of these properties, so the assertion is on the value that would lay
 * the element out, which is the thing that regressed. (`backdrop-filter` above is on the
 * text because jsdom does not resolve it at all — that is a compromise where there is no
 * choice, not a pattern to reach for where there is.)
 */
describe('the stylesheet undoes what an <a> brings with it', () => {
  it("keeps a rail item on the line height the design was drawn on", async () => {
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    await waitFor(() => expect(rail.querySelectorAll('.nav-count')).toHaveLength(3))
    const items = [...rail.querySelectorAll<HTMLElement>('a.nav-item')]
    // Every item, not the first: the offset accumulates, so the one that showed the fault
    // worst is the last one. Five since FS-604's Alerts queue joined the rail.
    expect(items).toHaveLength(5)
    for (const item of items) expect(getComputedStyle(item).lineHeight).toBe('normal')
  })

  it('leaves a load reference unlined, though React renders it as a link', () => {
    mount(<LoadTable rows={[load()]} areas={[area()]} onOpen={() => {}} />)
    const reference = document.querySelector<HTMLElement>('a.linklike')
    expect(reference?.tagName).toBe('A')
    expect(getComputedStyle(reference as HTMLElement).textDecoration).toBe('none')
  })
})
