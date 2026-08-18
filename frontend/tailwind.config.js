/** UX §2 design tokens.
 *
 *  SAC-60. The palette is white-primary with a warm light-brown/grey secondary, asked
 *  for directly. The dark theme it replaces was chosen for a control room; this runs on
 *  a mill office PC by a window, where a dark screen is a mirror.
 *
 *  ## Two groups, and the split is load-bearing
 *
 *  **Neutrals** (`surface*`, `line*`, `ink*`) are the new palette and carry no meaning.
 *  Every one of them is a semantic name rather than a shade number: `bg-surface`, not
 *  `bg-white`. Naming the role instead of the colour is what made this recolour a
 *  mapping table rather than a hunt — and it is what makes the next one one edit.
 *
 *  **Status and category colours are unchanged, deliberately.** `ok`/`warn`/`critical`/
 *  `info` carry counting meaning, and `person`/`vehicleTint`/`animalTint` are the SAME
 *  hex values `overlay.py` burns into the video (HEX_HUMAN / HEX_VEHICLE / HEX_ANIMAL).
 *  A cyan box on the video whose badge in the panel is a different cyan makes the
 *  operator work out which number it belongs to, so those hexes are pinned in both
 *  places and a test asserts they agree.
 *
 *  ## Contrast, on a white background this time
 *
 *  Inverting a palette silently changes every contrast ratio. Measured against
 *  `surface` (#ffffff):
 *
 *    ink         #1c1917   17.49:1   AA body
 *    inkMuted    #57534e    7.63:1   AA body
 *    inkFaint    #78716c    4.80:1   AA body
 *    accent      #7c5f45    5.87:1   AA body
 *    critical    #dc2626    4.83:1   AA body
 *    info        #2563eb    5.17:1   AA body
 *    vehicleTint #c026d3    4.71:1   AA body
 *    warn        #ea580c    3.56:1   AA LARGE only
 *    person      #0891b2    3.68:1   AA LARGE only
 *    ok          #16a34a    3.30:1   AA LARGE only
 *    animalTint  #ca8a04    2.94:1   FAILS both
 *
 *  So: `ok`, `warn` and `person` are used at 18px+ or as a fill with dark text on top,
 *  and `animalTint` is never text on white at all — it is a border, a dot, or a fill.
 *  Every status also carries its word, so none of this is the only signal (UX
 *  accessibility note). Written down because inverting a palette silently changes every
 *  one of these ratios while the rule about them stays the same.
 */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        // ── Neutrals: white primary, warm light brown/grey secondary ──────
        /** Cards, panels, anything the eye should read as "the page". */
        surface: '#ffffff',
        /** The page behind the cards. Warm rather than grey, so white panels lift
         *  off it — a white card on a pure-white page has no edge at all. */
        surfaceMuted: '#f8f6f3',
        /** Secondary blocks: table headers, inert buttons, the inside of a well. */
        surfaceSunken: '#efe9e1',
        /** Hairlines. Light brown rather than grey for the same reason as above. */
        line: '#e3dcd2',
        /** A border that has to be seen — an input, a focused control. */
        lineStrong: '#cbc0b2',
        /** Primary text. */
        ink: '#1c1917',
        /** Secondary text: labels, captions, anything supporting a number. */
        inkMuted: '#57534e',
        /** Tertiary text. 4.80:1 on white — AA for body, so it is safe at any size. */
        inkFaint: '#78716c',
        /** Interactive: the active nav item, links, the primary action. A warm brown
         *  from the same family as the neutrals, kept clear of ok/warn/critical/info
         *  so an accent can never be mistaken for a counting state. */
        accent: '#7c5f45',
        accentSoft: '#f2ece4',

        // ── Meaning. Unchanged hexes; see the header note. ─────────────────
        ok: '#16a34a',
        warn: '#ea580c',
        critical: '#dc2626',
        info: '#2563eb',
        neutral: '#475569',
        person: '#0891b2',
        vehicleTint: '#c026d3',
        animalTint: '#ca8a04',

        // ── Text-safe variants of the same hues ────────────────────────────
        //
        // The colours above are the video's. Several of them fail AA as small text on
        // white (see the table at the top of this file), and a badge is small text on a
        // pale tint of its own hue — the worst case of all.
        //
        // So each hue gets a darker sibling used ONLY for text and icons. Measured
        // against white, and against a /12 tint of themselves, which is what a badge
        // actually sits on:
        //
        //   okDeep      #15803d   5.02:1 / 4.65:1
        //   warnDeep    #c2410c   5.18:1 / 4.80:1
        //   animalDeep  #a16207   4.92:1 / 4.56:1
        //   personDeep  #0e7490   5.36:1 / 4.97:1
        //   vehicleDeep #a21caf   6.32:1 / 5.86:1
        //   infoDeep    #1d4ed8   6.70:1 / 6.21:1
        //
        // They are NOT used for boxes on the video, so overlay parity is untouched: the
        // same hue family, one readable, one drawn.
        okDeep: '#15803d',
        warnDeep: '#c2410c',
        animalDeep: '#a16207',
        personDeep: '#0e7490',
        vehicleDeep: '#a21caf',
        infoDeep: '#1d4ed8',
      },
      boxShadow: {
        /** One elevation, used for every card. A palette with two greys and five
         *  shadow depths reads as five different kinds of card. */
        card: '0 1px 2px 0 rgb(28 25 23 / 0.04), 0 1px 3px 0 rgb(28 25 23 / 0.06)',
      },
    },
  },
  plugins: [],
}
