import '@testing-library/jest-dom/vitest'
import css from './index.css?raw'

/**
 * The application's real stylesheet, in every test's document.
 *
 * It is here rather than in the tests that need it because the theme is not decoration in
 * this application — it is eight palettes × two grounds of CSS custom properties, and a
 * test that asserts a theme change while no stylesheet is loaded can only ever assert that
 * an attribute was written. With the sheet present, `getComputedStyle` resolves the tokens
 * that would actually paint the page, so the assertion is about the colour and not about
 * the class name.
 *
 * jsdom does not substitute `var()` into ordinary properties, which is why the theme tests
 * read the custom properties themselves.
 */
const style = document.createElement('style')
style.textContent = css
document.head.append(style)
