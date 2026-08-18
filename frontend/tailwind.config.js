/** UX §2 design tokens. The same hex values the burned-in overlay uses, so a box
 *  on the video and its badge in the panel cannot drift apart. */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ok: '#16a34a',
        warn: '#ea580c',
        critical: '#dc2626',
        info: '#2563eb',
        neutral: '#475569',
        // SAC-41 presence categories. The same hexes overlay.py draws with
        // (HEX_HUMAN / HEX_VEHICLE / HEX_ANIMAL), for the reason at the top of this
        // file: a cyan box on the video whose badge in the panel is a different cyan
        // makes the operator work out which number it belongs to.
        //
        // None of them may be ok/warn/critical/info — those carry sack-counting meaning,
        // and a person in "counted" blue would read as cargo.
        person: '#0891b2',
        vehicleTint: '#c026d3',
        animalTint: '#ca8a04',
      },
    },
  },
  plugins: [],
}
