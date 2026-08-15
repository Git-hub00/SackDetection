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
      },
    },
  },
  plugins: [],
}
