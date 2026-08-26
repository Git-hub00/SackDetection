/**
 * The navigation rail's icons.
 *
 * They were single text glyphs, and three of them were wrong for the same reason: a glyph
 * is whatever the font decides. `▤` for Dashboard and `▦` for Loads are two block-fill
 * characters that render nearly identically at 13px, so the two most-used destinations in
 * the product looked the same; `◉` for Cameras was a circle, which says nothing about a
 * camera.
 *
 * Inline SVG instead, drawn on one 16-unit grid with one stroke weight, and coloured with
 * `currentColor` so every state the rail already has — idle, hover, active, collapsed —
 * keeps working without a second set of rules. Inline rather than a sprite or a font
 * because the rail is four icons: a request for a file, or a dependency, would cost more
 * than the markup does.
 *
 * Each icon says what the destination IS rather than being decorative:
 *   dashboard — the overview panel, one wide pane over two small ones
 *   cameras   — a CCTV body on its wall mount, with a lens
 *   loads     — a truck, which is what a load ON this product is
 *   settings  — a gear
 */

export type NavIconName = 'dashboard' | 'cameras' | 'loads' | 'settings' | 'chevron'

/** One grid, one weight, so four icons look like a set rather than four choices. */
const SIZE = 16
const COMMON = {
  width: 15,
  height: 15,
  viewBox: `0 0 ${SIZE} ${SIZE}`,
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.4,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  // Decorative: every caller supplies the destination's name in text or in `aria-label`,
  // so announcing the drawing as well would read the destination twice.
  'aria-hidden': true,
  focusable: false,
}

export function NavIcon({ name, open = true }: { name: NavIconName; open?: boolean }) {
  switch (name) {
    case 'dashboard':
      // One wide pane over two narrow ones — the shape of the overview screen itself,
      // and deliberately unlike the truck below at a glance as well as up close.
      return (
        <svg {...COMMON}>
          <rect x="2" y="2.5" width="12" height="4.5" rx="1" />
          <rect x="2" y="9" width="5" height="4.5" rx="1" />
          <rect x="9" y="9" width="5" height="4.5" rx="1" />
        </svg>
      )
    case 'cameras':
      // A camera body angled on its mount, with a lens and the bracket it hangs from:
      // recognisable as CCTV at 15px, which a circle is not.
      return (
        <svg {...COMMON}>
          <path d="M2 5.4 11 3l1.6 4.2L3.6 9.6z" />
          <circle cx="6.4" cy="6.4" r="1.5" />
          <path d="M8.6 9.1 9.4 12" />
          <path d="M6.3 13h6" />
          <path d="M12.6 7.2 14 6.7" />
        </svg>
      )
    case 'loads':
      // A truck. On this product a "load" IS a truck at a bay being loaded, so the icon
      // names the thing rather than abstracting it into another set of blocks.
      return (
        <svg {...COMMON}>
          <path d="M1.8 4.2h7.4v6.3H1.8z" />
          <path d="M9.2 6.6h2.4L14 8.9v1.6H9.2z" />
          <circle cx="4.6" cy="12.1" r="1.5" />
          <circle cx="11.4" cy="12.1" r="1.5" />
          <path d="M6.1 12.1h3.8" />
        </svg>
      )
    case 'settings':
      return (
        <svg {...COMMON}>
          <circle cx="8" cy="8" r="2.1" />
          <path d="M8 1.9v1.6M8 12.5v1.6M2.7 8H1.1M14.9 8h-1.6M4.2 4.2 3.1 3.1M12.9 12.9l-1.1-1.1M4.2 11.8 3.1 12.9M12.9 3.1l-1.1 1.1" />
        </svg>
      )
    case 'chevron':
      // The rail's own control. `open` points the way the rail will go, which is the only
      // thing the arrow has to say — the word beside it was saying it a second time.
      return (
        <svg {...COMMON}>
          {open ? <path d="M10 4 6 8l4 4" /> : <path d="M6 4l4 4-4 4" />}
        </svg>
      )
  }
}
