/**
 * The eight themes, and the two grounds each one comes in.
 *
 * The values here are ONLY the three colours the theme button previews — the page, the
 * card and the accent. The tokens that actually paint the application live in
 * `index.css`, copied verbatim from the approved prototype, keyed on
 * `[data-skin]` and `[data-theme="dark"][data-skin]`.
 *
 * That split is deliberate and it is the one thing not to "tidy up" later: a theme is
 * the WHOLE page — background, surface, borders, text and accent — and expressing it as
 * custom properties is what lets `--accent-subtle` and `--ring` be derived from
 * `--accent` with `color-mix()` instead of being restated eight times. Sixteen sets of
 * Tailwind classes would have to restate them, and the first one somebody forgot would
 * leave a surface on the old hue.
 *
 * So this file must never become a second source of truth for a colour. If a swatch here
 * disagrees with the stylesheet, the stylesheet is right — and `theme.test.ts` fails,
 * because it reads both.
 */

export type Mode = 'light' | 'dark'
export type SkinId =
  | 'graphite'
  | 'ocean'
  | 'glass'
  | 'charcoal'
  | 'paddy'
  | 'indigo'
  | 'clay'
  | 'plum'

export interface Shade {
  bg: string
  surface: string
  accent: string
}

export interface Theme {
  id: SkinId
  name: string
  light: Shade
  dark: Shade
}

export const THEMES: Theme[] = [
  {
    id: 'graphite',
    name: 'Graphite',
    light: { bg: '#ffffff', surface: '#ffffff', accent: '#5b6b8c' },
    dark: { bg: '#10141b', surface: '#191e27', accent: '#8f9fc2' },
  },
  {
    id: 'ocean',
    name: 'Ocean',
    light: { bg: '#f1f7fc', surface: '#ffffff', accent: '#0d6e9c' },
    dark: { bg: '#061824', surface: '#0e2637', accent: '#48b0e0' },
  },
  {
    id: 'glass',
    name: 'Glass',
    light: { bg: '#e7edf7', surface: 'rgba(255,255,255,.66)', accent: '#4a6fa5' },
    dark: { bg: '#111a2b', surface: 'rgba(255,255,255,.09)', accent: '#7fa8e0' },
  },
  {
    id: 'charcoal',
    name: 'Charcoal',
    light: { bg: '#f7f6f3', surface: '#ffffff', accent: '#7a6a54' },
    dark: { bg: '#131211', surface: '#1e1c19', accent: '#d99a4e' },
  },
  {
    id: 'paddy',
    name: 'Paddy green',
    light: { bg: '#f5f8f1', surface: '#ffffff', accent: '#2f7a3f' },
    dark: { bg: '#0d140f', surface: '#16211a', accent: '#5cb96f' },
  },
  {
    id: 'indigo',
    name: 'Indigo',
    light: { bg: '#f5f4fc', surface: '#ffffff', accent: '#4c50a8' },
    dark: { bg: '#11101e', surface: '#1b1a2e', accent: '#8b8fe0' },
  },
  {
    id: 'clay',
    name: 'Clay',
    light: { bg: '#fbf5ef', surface: '#ffffff', accent: '#b05c2e' },
    dark: { bg: '#16100c', surface: '#221a14', accent: '#d5814d' },
  },
  {
    id: 'plum',
    name: 'Plum',
    light: { bg: '#faf4f8', surface: '#ffffff', accent: '#8a3f72' },
    dark: { bg: '#160f15', surface: '#221820', accent: '#c477a8' },
  },
]

export const DEFAULT_SKIN: SkinId = 'graphite'
export const DEFAULT_MODE: Mode = 'light'

export const themeById = (id: string): Theme => THEMES.find((t) => t.id === id) ?? THEMES[0]
export const shadeOf = (theme: Theme, mode: Mode): Shade => theme[mode]
