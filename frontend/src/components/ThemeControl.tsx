/**
 * The theme control: sun, moon, and a swatch button that opens the eight colours.
 *
 * Three buttons sharing their borders so they read as one control with one thing chosen.
 * The third is not a mode — it is pressed only while its list is open — and its icon is a
 * miniature of the theme in force (page, card, accent) rather than three tints of one
 * colour, because choosing a theme changes the whole page and the button should look like
 * what it does.
 */

import { useEffect, useState } from 'react'
import { useTheme } from '../theme/ThemeProvider'
import { shadeOf, themeById, THEMES } from '../theme/themes'
import { useToast } from './Toast'

export function ThemeControl() {
  const { mode, skin, setMode, setSkin } = useTheme()
  const [open, setOpen] = useState(false)
  const toast = useToast()
  const shade = shadeOf(themeById(skin), mode)

  // A click anywhere else closes the list. Registered on the document rather than on a
  // backdrop element so the click that closes it also does whatever it was aimed at.
  useEffect(() => {
    if (!open) return
    const close = () => setOpen(false)
    document.addEventListener('click', close)
    return () => document.removeEventListener('click', close)
  }, [open])

  return (
    <>
      <div className="seg">
        <button
          type="button"
          className="seg-btn"
          title="Light"
          aria-label="Light"
          aria-pressed={mode === 'light'}
          onClick={(e) => {
            e.stopPropagation()
            setOpen(false)
            setMode('light')
            toast('Light', '☀')
          }}
        >
          ☀
        </button>
        <button
          type="button"
          className="seg-btn"
          title="Dark"
          aria-label="Dark"
          aria-pressed={mode === 'dark'}
          onClick={(e) => {
            e.stopPropagation()
            setOpen(false)
            setMode('dark')
            toast('Dark', '☾')
          }}
        >
          ☾
        </button>
        <button
          type="button"
          className="seg-btn"
          title="Colour"
          aria-label="Colour"
          aria-pressed={open}
          onClick={(e) => {
            e.stopPropagation()
            setOpen((was) => !was)
          }}
        >
          <span className="seg-swatches">
            <i style={{ background: shade.bg }} />
            <i style={{ background: shade.surface }} />
            <i style={{ background: shade.accent }} />
          </span>
        </button>
      </div>

      {open && (
        <div className="pop" id="colourPop">
          <div className="pop-h">{`Theme · ${mode === 'dark' ? 'dark' : 'light'}`}</div>
          {THEMES.map((theme) => {
            const preview = shadeOf(theme, mode)
            const chosen = theme.id === skin
            return (
              <button
                type="button"
                key={theme.id}
                className="pop-i"
                aria-pressed={chosen}
                onClick={(e) => {
                  e.stopPropagation()
                  setSkin(theme.id)
                  setOpen(false)
                  toast(`${theme.name} theme`, '◧')
                }}
              >
                {/* The preview shows the page, the card and the accent side by side, so
                    the choice looks like what it does — a whole page, not a button. */}
                <span className="prev" style={{ background: preview.bg }}>
                  <i style={{ background: preview.surface }} />
                  <i style={{ background: preview.accent }} />
                </span>
                <span>{theme.name}</span>
                {chosen && <span className="tick">✓</span>}
              </button>
            )
          })}
        </div>
      )}
    </>
  )
}
