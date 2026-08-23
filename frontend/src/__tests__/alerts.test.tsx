/**
 * The alert surface, on screen — FS-602, FS-604, and row 2j.
 *
 * `grep -rln "api/alerts" src/` used to find the client function and no caller. Every
 * SYSTEM write failure, every counting uncertainty, every camera outage period, the clock
 * skew and the storage alert were served end to end on the wire and read by nothing, so a
 * load could be short by a sack and no screen said it.
 *
 * These tests are written to the harness's two rules: assert on what is RENDERED, and never
 * on "the mock was called". Even the question a surface ASKS — `active` or `unreviewed` — is
 * asserted through the screen: the fixture answers the two with two different lists, so a
 * surface that asks the wrong one renders the wrong words. Answering one of those questions
 * with the other is precisely the fault `system.py` records.
 */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import css from '../index.css?raw'
import caveatsSrc from '../components/Caveats.tsx?raw'
import { countSheet } from '../countSheet'
import { AlertBanners, newestFirst, severityWords } from '../components/AlertBanners'
import { isShort } from '../components/Caveats'
import { CameraTile } from '../components/CameraTile'
import { LoadTable } from '../components/LoadTable'
import { Alerts } from '../pages/Alerts'
import { CameraDetail } from '../pages/CameraDetail'
import { Dashboard } from '../pages/Dashboard'
import { LoadDetail } from '../pages/LoadDetail'
import { Loads } from '../pages/Loads'
import {
  alert,
  area,
  at,
  camera,
  dashboard,
  detail,
  fakeApi,
  load,
  mount,
  page,
  Refuse,
} from './harness'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** The sentence the server composes for a load that lost a count. */
const SHORT =
  'A sack counted on this load could not be saved, so this total may be lower than what ' +
  'was counted. Check it against the weighbridge before you use this figure, and see ' +
  'Alerts for what failed and when.'

/**
 * An `/api/alerts` fixture that answers the two questions DIFFERENTLY.
 *
 * The harness passes the query string to a route function for exactly this — "one path
 * answers several questions here" — and it is what lets these tests assert on the screen
 * rather than on a recorded request. A surface that asked the wrong question gets the wrong
 * list back and renders it, which is a visible failure instead of a mock assertion.
 */
const alertsByQuestion =
  (active: unknown[], unreviewed: unknown[]) => (_body: unknown, search: string) =>
    search.includes('active') ? active : unreviewed

// ── FS-602, the banner strip ───────────────────────────────────────────────

describe('the banner strip says what is wrong right now', () => {
  it('renders the server sentence for a camera that is down', async () => {
    fakeApi({ '/api/alerts': [alert()] })
    mount(<Dashboard />)
    // The FS-601 catalogue heading, verbatim — the words the FSD's own table quotes.
    expect(
      await screen.findByText(/Camera Offline — Sack Count May Be Incomplete/),
    ).toBeInTheDocument()
    // And the row's own detail under it, which is the half that says WHICH camera.
    expect(
      screen.getByText('Main gate — loading side has sent nothing since 06:31.'),
    ).toBeInTheDocument()
  })

  it('shows nothing at all when nothing is wrong', async () => {
    // A clean mill gets no strip: not an empty box, not "all clear". An empty state where
    // a warning would go is a thing to scroll past, and then the real one is too.
    fakeApi({ '/api/alerts': [] })
    const { view } = mount(<Dashboard />)
    await screen.findByText('Sacks loaded today')
    expect(view.container.querySelector('.banners')).toBeNull()
    expect(view.container.querySelector('.banner')).toBeNull()
  })

  it('says so when the alerts could not be read, instead of looking clear', async () => {
    // An empty strip is a claim that nothing is wrong. That claim must not be made on the
    // strength of a request that failed — the `EmptyBecause` rule, on a surface whose
    // normal state is silence.
    fakeApi({ '/api/alerts': new Refuse(503, 'the database is not answering') })
    mount(<Dashboard />)
    expect(
      await screen.findByText(/Alerts could not be read: the database is not answering/),
    ).toBeInTheDocument()
    expect(screen.getByText(/Counting itself is not affected/)).toBeInTheDocument()
  })

  it('shows what is still happening, not what nobody has read', async () => {
    // The property `system.py` carries a scar about: driving the strip off `unreviewed`
    // removed the "Camera Offline — Sack Count May Be Incomplete" banner from a camera
    // that was still down, because somebody had ticked it.
    //
    // Asserted through a fixture that answers the two questions with two different lists,
    // so a strip that asked the wrong one renders the wrong words rather than merely
    // failing a mock check.
    const stillDown = alert({ id: 1, banner: 'Camera Offline — Sack Count May Be Incomplete' })
    const overAndUnread = alert({
      id: 2,
      banner: 'System error — counts may be affected',
      ended_at: at('06:41'),
    })
    fakeApi({ '/api/alerts': alertsByQuestion([stillDown], [overAndUnread]) })
    mount(<Dashboard />)
    expect(await screen.findByText(/Camera Offline/)).toBeInTheDocument()
    expect(screen.queryByText(/System error/)).toBeNull()
  })

  it('clears on a condition ENDING, not only on a new one starting', async () => {
    // The claim `useAlerts.ts` makes, now tested. A strip that only listened for `opened`
    // would keep the "Camera Offline" banner up after the camera came back — a banner
    // nothing can clear is as misleading as one that never appeared, and the server
    // publishes `closed` and `reviewed` as well as `opened`.
    let down = true
    fakeApi({ '/api/alerts': () => (down ? [alert()] : []) })
    const { socket } = mount(<Dashboard />)
    expect(await screen.findByText(/Camera Offline/)).toBeInTheDocument()

    down = false
    socket.emit({
      t: 'alert',
      event: 'closed',
      id: 1,
      code: 'CAMERA_OFFLINE',
      severity: 'red',
      camera_id: 1,
      session_id: null,
    })
    await waitFor(() => expect(screen.queryByText(/Camera Offline/)).toBeNull())
  })

  it('follows a condition whose words changed under the same row', async () => {
    // `updated`, which is a disk going from "recording will stop at 95%" to "recording has
    // STOPPED" — one episode, one row, and only the second half has a consequence. A strip
    // that ignored this event would keep announcing the harmless version for ever.
    let words = 'Storage at 90%, recording will stop at 95%.'
    fakeApi({
      '/api/alerts': () => [
        alert({ id: 5, code: 'STORAGE', banner: 'Storage nearly full', message: words }),
      ],
    })
    const { socket } = mount(<Dashboard />)
    expect(await screen.findByText(/recording will stop/)).toBeInTheDocument()

    words = 'Storage at 95%, recording and uploads have STOPPED.'
    socket.emit({
      t: 'alert',
      event: 'updated',
      id: 5,
      code: 'STORAGE',
      severity: 'red',
      camera_id: null,
      session_id: null,
    })
    expect(await screen.findByText(/have STOPPED/)).toBeInTheDocument()
    expect(screen.queryByText(/recording will stop/)).toBeNull()
  })

  it('carries the severity in words as well as in colour', () => {
    // `ux-design.md` §7: alerts never rely on colour alone. A red-green blindness or a
    // monochrome screen must lose nothing.
    mount(
      <AlertBanners
        alerts={[
          alert({ id: 1, severity: 'red' }),
          alert({ id: 2, severity: 'orange', code: 'POOR_VIEW', banner: 'Poor Camera View' }),
        ]}
      />,
    )
    expect(screen.getByText(/Serious ·/)).toBeInTheDocument()
    expect(screen.getByText(/Warning ·/)).toBeInTheDocument()
    expect(document.querySelector('.banner--red')).not.toBeNull()
    expect(document.querySelector('.banner--orange')).not.toBeNull()
  })

  it('will not paint a severity it does not know as the gentler of the two', () => {
    // The mistake `AlertService.spec_for` refuses on the way in: a code defaulting to
    // orange renders a red condition as a soft warning. Refused on the way out too.
    mount(<AlertBanners alerts={[alert({ severity: 'puce' })]} />)
    expect(document.querySelector('.banner--orange')).toBeNull()
    expect(document.querySelector('.banner--unknown')).not.toBeNull()
    expect(screen.getByText(/Unrated ·/)).toBeInTheDocument()
  })

  it('puts the newest condition first', () => {
    const older = alert({ id: 1, started_at: at('06:00'), banner: 'Older thing' })
    const newer = alert({ id: 2, started_at: at('07:00'), banner: 'Newer thing' })
    expect(newestFirst([older, newer]).map((a) => a.id)).toEqual([2, 1])
  })

  it('falls back to the code when the catalogue heading is missing', () => {
    // A server older than `banner` must not render a blank line — which reads as a message
    // that failed to load rather than as a condition nobody named.
    mount(<AlertBanners alerts={[alert({ banner: '' })]} />)
    expect(screen.getByText(/CAMERA_OFFLINE/)).toBeInTheDocument()
  })

  it('does not print the same sentence twice', () => {
    mount(<AlertBanners alerts={[alert({ message: 'Same words', banner: 'Same words' })]} />)
    expect(screen.getAllByText('Serious · Same words')).toHaveLength(1)
    expect(document.querySelector('.banner-detail')).toBeNull()
  })

  it('names both severities in words that are not the colour', () => {
    expect(severityWords('red').word).toBe('Serious')
    expect(severityWords('orange').word).toBe('Warning')
    expect(severityWords('mauve').word).toBe('Unrated')
  })
})

// ── FS-604, the review queue ───────────────────────────────────────────────

describe('the review queue', () => {
  const lostCount = alert({
    id: 9001,
    code: 'SYSTEM',
    severity: 'red',
    banner: 'System error — counts may be affected',
    message: 'Event write failed — count unchanged: connection reset by peer',
    session_id: 1042,
    started_at: at('06:41'),
    // Closed as written: the write failed at an instant. This is why no banner can carry
    // it and why this screen is one of its only two surfaces.
    ended_at: at('06:41'),
    extra: null,
  })

  it('shows what nobody has read, including a condition that has ended', async () => {
    // The other half of the pair above, and the reason the queue exists: a write failure
    // is written CLOSED, so it can never be on the banner strip. If this screen asked
    // `active` it would be empty exactly when it mattered most.
    const stillDown = alert({ id: 1, banner: 'Camera Offline — Sack Count May Be Incomplete' })
    fakeApi({ '/api/alerts': alertsByQuestion([stillDown], [lostCount]) })
    mount(<Alerts />)
    expect(await screen.findByText(/Event write failed — count unchanged/)).toBeInTheDocument()
    expect(screen.queryByText(/Camera Offline/)).toBeNull()
  })

  it('lists a lost count with the load it belongs to', async () => {
    fakeApi({ '/api/alerts': [lostCount] })
    mount(<Alerts />)
    expect(await screen.findByText(/Event write failed — count unchanged/)).toBeInTheDocument()
    // The load is a link, because settling the dispute means opening it.
    expect(screen.getByRole('link', { name: 'L-1042' })).toHaveAttribute('href', '/loads/1042')
  })

  it('says all clear when the queue is genuinely empty', async () => {
    fakeApi({ '/api/alerts': [] })
    mount(<Alerts />)
    expect(await screen.findByText('No unreviewed alerts — all clear.')).toBeInTheDocument()
  })

  it('does not say all clear when a filter is what emptied the list', async () => {
    // Two different facts. "All clear" is a claim about the mill and must not be made
    // because somebody typed in the search box.
    fakeApi({ '/api/alerts': [lostCount] })
    mount(<Alerts />)
    await screen.findByText(/Event write failed/)
    await userEvent.type(screen.getByLabelText('Search alerts'), 'a lorry from Chennai')
    expect(await screen.findByText('No alerts match what you searched for.')).toBeInTheDocument()
    expect(screen.queryByText('No unreviewed alerts — all clear.')).toBeNull()
  })

  it('never says the queue is empty because the read failed', async () => {
    fakeApi({ '/api/alerts': new Refuse(503, 'the database is not answering') })
    mount(<Alerts />)
    expect(
      await screen.findByText('The alerts could not be read: the database is not answering'),
    ).toBeInTheDocument()
    expect(screen.queryByText('No unreviewed alerts — all clear.')).toBeNull()
  })

  it('marks one reviewed and re-reads the queue from the server', async () => {
    let reviewed = false
    fakeApi({
      '/api/alerts': () => (reviewed ? [] : [lostCount]),
      'POST /api/alerts/9001/review': () => {
        reviewed = true
        return { ...lostCount, reviewed_at: at('09:00') }
      },
    })
    mount(<Alerts />)
    await userEvent.click(await screen.findByRole('button', { name: 'Mark reviewed' }))
    // Gone because the SERVER says it is gone, not because the row was hidden locally. A
    // row hidden here with `reviewed_at` still NULL would return on the next poll, which
    // reads as the button having quietly failed.
    expect(await screen.findByText('No unreviewed alerts — all clear.')).toBeInTheDocument()
  })

  it('does not leave the rail badge contradicting the list it opens', async () => {
    // Measured in a browser and it was wrong: ticking a row took the list from 3 to 2 and
    // left the badge reading 3. Two answers to one question, inches apart, with nothing to
    // say which was current.
    //
    // Both readers ask the same question, so both must move together. The socket is not
    // what does it here — this is the tab that made the change, and it must not contradict
    // itself while the news goes round the houses.
    let reviewed = false
    fakeApi({
      '/api/alerts': () => (reviewed ? [] : [lostCount]),
      '/api/sessions': page([]),
      'POST /api/alerts/9001/review': () => {
        reviewed = true
        return { ...lostCount, reviewed_at: at('09:00') }
      },
    })
    const { App } = await import('../App')
    mount(<App />, { route: '/alerts' })
    const rail = document.querySelector('.rail') as HTMLElement
    const badge = within(rail).getByRole('link', { name: /Alerts/ })
    await waitFor(() => expect(badge.textContent?.trim()).toBe('⚠ Alerts1'))

    await userEvent.click(await screen.findByRole('button', { name: 'Mark reviewed' }))
    await screen.findByText('No unreviewed alerts — all clear.')
    await waitFor(() => expect(badge.textContent?.trim()).toBe('⚠ Alerts0'))
  })

  it('keeps the row and says why when marking it reviewed fails', async () => {
    fakeApi({
      '/api/alerts': [lostCount],
      'POST /api/alerts/9001/review': new Refuse(503, 'the database is not answering'),
    })
    mount(<Alerts />)
    await userEvent.click(await screen.findByRole('button', { name: 'Mark reviewed' }))
    expect(
      await screen.findByText(/could not be marked as looked at: the database is not answering/),
    ).toBeInTheDocument()
    // Still in the list, which is the truth: nothing was stamped.
    expect(screen.getByText(/Event write failed/)).toBeInTheDocument()
  })

  it('filters by type without hiding what else is in the queue', async () => {
    const view = alert({ id: 9002, code: 'POOR_VIEW', banner: 'Poor Camera View' })
    fakeApi({ '/api/alerts': [lostCount, view] })
    mount(<Alerts />)
    await screen.findByText(/Event write failed/)
    await userEvent.selectOptions(screen.getByLabelText('Type of alert'), 'POOR_VIEW')
    expect(screen.queryByText(/Event write failed/)).toBeNull()
    expect(screen.getByText(/Poor Camera View/)).toBeInTheDocument()
    // The footer says what is on screen out of what was read, so "no match" can never be
    // mistaken for "no such alert".
    expect(screen.getByText(/Showing 1 of 2 unreviewed/)).toBeInTheDocument()
  })

  it('says which conditions are still happening', async () => {
    fakeApi({ '/api/alerts': [lostCount, alert({ id: 9003 })] })
    mount(<Alerts />)
    await screen.findByText(/Event write failed/)
    // The open outage says so; the closed write failure does not. An operator deciding
    // what to do about a row needs to know whether it is over.
    expect(screen.getAllByText(/still happening/)).toHaveLength(1)
  })

  it('names the site rather than a camera for a site-wide alert', async () => {
    fakeApi({
      '/api/alerts': [alert({ camera_id: null, code: 'STORAGE', banner: 'Storage nearly full' })],
    })
    mount(<Alerts />)
    expect(await screen.findByText(/The whole site/)).toBeInTheDocument()
  })
})

// ── Row 2j: the load whose total is short ──────────────────────────────────

describe("a load whose total is short says so on its own page", () => {
  it('renders the server sentence above every other caveat', async () => {
    fakeApi({
      '/api/sessions/1042': detail({ id: 1042, count_integrity: SHORT, alert_count: 1 }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    const said = await screen.findByText(SHORT)
    expect(said).toBeInTheDocument()
    // The figure is not softened, hidden or recomputed. The count stays the count and the
    // fact sits beside it — the standard every other caveat on this page is held to.
    expect(document.querySelector('.stat-value')).toHaveTextContent('412')
    // The one caveat that carries the severity, because it is the only one saying the
    // number above it is wrong rather than saying what it does not cover.
    expect(said).toHaveClass('short-count')
    expect(said).toHaveClass('stat-note')
  })

  it('leaves a load whose total is whole completely unmarked', async () => {
    // The half most likely to be broken by an over-eager fix. A page that marks every load
    // is worth exactly what a page that marks none is worth, which is where this started.
    fakeApi({ '/api/sessions/1042': detail({ id: 1042 }) })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.querySelector('.short-count')).toBeNull()
    expect(view.container.textContent).not.toContain('weighbridge')
  })

  it('does not mark a load that merely has alerts on it', async () => {
    // An uncertainty is a flag on an event INSIDE the count; this mark says the count is
    // short. A page driven off `alert_count` would put "check the weighbridge" on every
    // ambiguous carry.
    fakeApi({
      '/api/sessions/1042': detail({
        id: 1042,
        alert_count: 4,
        unreviewed_alert_count: 4,
        count_integrity: null,
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.querySelector('.short-count')).toBeNull()
  })

  it('keeps the coverage sentence and the short-count sentence as two separate facts', async () => {
    // A load can be both: some footage missing AND a count lost. They answer different
    // questions and are rendered as two sentences, in the order that puts the stronger
    // claim first.
    fakeApi({
      '/api/sessions/1042': detail({
        id: 1042,
        count_integrity: SHORT,
        has_unverified_gap: true,
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText(SHORT)
    expect(screen.getByText('Some footage from this load is missing.')).toBeInTheDocument()
    const notes = [...view.container.querySelectorAll('.stat-note')].map((n) => n.textContent)
    expect(notes.indexOf(SHORT)).toBeLessThan(
      notes.indexOf('Some footage from this load is missing.'),
    )
  })
})

describe('the loads table', () => {
  it('marks a row whose total is short', () => {
    mount(
      <LoadTable
        rows={[load({ id: 1042, count_integrity: SHORT })]}
        areas={[area()]}
        onOpen={() => {}}
      />,
    )
    // A row that is short must not be scannable as a clean one — somebody looking for the
    // load that disagrees with the weighbridge will not open each one to find out.
    expect(screen.getByText('total may be short')).toBeInTheDocument()
    expect(document.querySelector('.pill--short')).not.toBeNull()
  })

  it('leaves a clean row clean', () => {
    mount(<LoadTable rows={[load({ id: 1042 })]} areas={[area()]} onOpen={() => {}} />)
    expect(screen.queryByText('total may be short')).toBeNull()
    expect(document.querySelector('.pill--short')).toBeNull()
  })

  it('shows how many flags on a row nobody has looked at, and nothing when none', () => {
    // FS-604: "Session records and history rows display their unreviewed-alert count until
    // zero." Until zero: a column of noughts trains the eye to stop reading the column.
    mount(
      <LoadTable
        rows={[
          load({ id: 1042, unreviewed_alert_count: 3 }),
          load({ id: 1043, unreviewed_alert_count: 0 }),
        ]}
        areas={[area()]}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText('3 to look at')).toBeInTheDocument()
    expect(screen.queryByText('0 to look at')).toBeNull()
  })
})

describe('the severity mark is actually visible', () => {
  it('does not paint the disc with the colour it paints the glyph', () => {
    // Measured in Chromium and it was wrong: `background:currentColor` beside `color` on
    // one element resolves both against the same value, so the mark rendered as a white
    // glyph on a white disc — an empty circle where the severity signal should be.
    //
    // Asserted on the shipped stylesheet text, and here is why: jsdom does not resolve
    // `currentColor` in `getComputedStyle`, so a computed-style assertion would have passed
    // over the bug it exists to catch. That is a vacuous test, and the same compromise
    // `theme.test.tsx` makes for `backdrop-filter` — stated rather than hidden.
    const rule = css.slice(css.indexOf('.banner-mark{'))
    const body = rule.slice(0, rule.indexOf('}'))
    expect(body).not.toContain('background:currentColor')
    // The ring is what makes it legible on either ground, so its absence is the regression.
    expect(body).toContain('border:1.5px solid currentColor')
  })

  it('gives the two severities different glyphs, so colour is never the only signal', () => {
    // `ux-design.md` §7: alerts never rely on colour alone.
    expect(severityWords('red').mark).not.toBe(severityWords('orange').mark)
    mount(<AlertBanners alerts={[alert({ severity: 'red' })]} />)
    expect(document.querySelector('.banner-mark')?.textContent).toBe('!')
  })
})

describe('the rail', () => {
  it('counts what the Alerts screen holds, not what is still happening', async () => {
    // `ux-design.md` §3 puts the unreviewed count on this badge. A badge counting active
    // conditions would show 1 and open an empty queue whenever somebody had already ticked
    // a condition that was still true — a badge that lies about its own destination.
    fakeApi({
      '/api/alerts': [alert({ id: 1 }), alert({ id: 2, ended_at: at('07:00') })],
      '/api/sessions': page([]),
    })
    const { App } = await import('../App')
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    await waitFor(() =>
      expect(within(rail).getByRole('link', { name: /Alerts/ }).textContent?.trim()).toBe(
        '⚠ Alerts2',
      ),
    )
  })

  it('shows no count rather than a zero when the queue could not be read', async () => {
    fakeApi({
      '/api/alerts': new Refuse(503, 'the database is not answering'),
      '/api/sessions': page([]),
    })
    const { App } = await import('../App')
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    const alerts = within(rail).getByRole('link', { name: /Alerts/ })
    // A 0 here would claim there is nothing to look at, which is a different statement
    // from "this could not be read" — the distinction the rest of the rail already makes.
    await waitFor(() => expect(alerts.textContent?.trim()).toBe('⚠ Alerts'))
  })
})

// ── SAC-91: every surface that prints a total ──────────────────────────────

/**
 * The invariant `Caveats.tsx` asserts — the LIST against the file, then every surface on it
 * against a real render.
 *
 * That file's header claimed "the table, the load's page, the camera screen and the
 * downloaded count sheet all say the same thing about the same load", and two of its own
 * four were not wired — found by a reviewer downloading the CSV, which is the only way a
 * missing line in a file nobody renders can be found. So the list is a table in that file
 * now, and the test below reads the table out of it, the way `test_unexplained_zero.py`
 * reads `COUNT_NOTE_KINDS` out of the same file.
 *
 * **That table test is all this used to be, and it was not enough.** The per-surface half
 * was `expect(/<CountIntegrity\b|isShort\(/.test(src)).toBe(true)` — a regex over the file's
 * text. A reviewer neutered the prop on `CameraDetail`, `LiveLoadCard`, `Loads`,
 * `LoadDialogs` and `CameraTile` while leaving the tag in place, and **all five survived
 * vitest and tsc, both exit 0**: five of the eight surfaces were silently unwireable, and
 * the only way to tell was a browser. A test that greps a component's source is the
 * anti-pattern this repository keeps finding defects behind — it proves a string is in a
 * file, and what an operator sees is a render.
 *
 * So each of the eight is now rendered with a short load and the SENTENCE (or the pill, for
 * the two surfaces that carry a mark) is asserted on screen. The comment this replaces
 * argued that a rendering test per surface "would need each screen's whole fixture set" —
 * the fixtures were already here, mounted by other tests in this suite, which is what made
 * the argument wrong.
 */
describe('every surface that prints a load total carries the caveat', () => {
  it('names the same eight surfaces in Caveats.tsx as the code wires', () => {
    const table = [...caveatsSrc.matchAll(/^ \* \| (?!Surface|---)(.+?) \| (.+?) \| `(.+?)` \((`.+?`)\) \|$/gm)]
    expect(table.length).toBe(8)
    const named = table.map((row) => row[4].replaceAll('`', ''))
    expect(new Set(named)).toEqual(
      new Set([
        'LoadTable.tsx',
        'LoadDetail.tsx',
        'countSheet.ts',
        'CameraDetail.tsx',
        'LiveLoadCard.tsx',
        'Loads.tsx',
        'LoadDialogs.tsx',
        'CameraTile.tsx',
      ]),
    )
  })

  // ── the five that a prop-neutering mutation used to survive ──────────────

  /** A running load whose total is short, shaped for the open-loads question. */
  const RUNNING_SHORT = detail({
    id: 1043,
    status: 'ACTIVE',
    area_id: 1,
    started_at: at('07:26'),
    ended_at: null,
    finalized_at: null,
    duration_s: null,
    loaded_count: 128,
    removed_count: 1,
    net_count: 127,
    count_integrity: SHORT,
  })

  /** `/api/sessions` answers the open loads and the finished ones; a fixture that ignored
   *  the filter would put a running load in the history table and call it a pass. */
  const openAndFinished =
    (open: unknown[], finished: unknown[] = []) =>
    (_body: unknown, search: string) =>
      page(search.includes('ACTIVE') ? open : finished)

  const runningShortApi = () =>
    fakeApi({
      '/api/sessions': openAndFinished([RUNNING_SHORT], [load()]),
      '/api/sessions/1043': RUNNING_SHORT,
      '/api/dashboard/today': dashboard({ loads_running: 1 }),
    })

  it("the camera screen prints the sentence under the truck's figure", async () => {
    // The screen somebody watches while the truck is loaded: 44px of figure, and for a
    // while nothing beside it to say the figure was short by one.
    runningShortApi()
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText(SHORT)).toBeInTheDocument()
  })

  it("the dashboard's live card prints the sentence under the live count", async () => {
    // The Dashboard's ONLY surface for this fault: the banner strip above this card renders
    // `ended_at IS NULL`, and a count-write failure is written closed.
    runningShortApi()
    const { view } = mount(<Dashboard />)
    expect(await screen.findByText(SHORT)).toBeInTheDocument()
    const pane = view.container.querySelector('.pane') as HTMLElement
    expect(within(pane).getByText(SHORT)).toBeInTheDocument()
  })

  it('the Loads running card prints the sentence', async () => {
    runningShortApi()
    mount(<Loads />)
    expect(await screen.findByText('Being loaded now — Main gate')).toBeInTheDocument()
    expect(screen.getByText(SHORT)).toBeInTheDocument()
  })

  it('the Finish dialog prints the sentence over the number it is asking about', async () => {
    // The last moment before the number becomes the load's record, reached the way an
    // operator reaches it — the button on the running card, not the component in isolation.
    runningShortApi()
    mount(<Loads />)
    await userEvent.click(await screen.findByRole('button', { name: 'Finish' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Finish this load and save the count?')).toBeInTheDocument()
    expect(within(dialog).getByText(SHORT)).toBeInTheDocument()
  })

  it('the camera grid tile carries the mark beside the count', () => {
    // A pill and not a sentence: a picture with a number on it has no room for three lines.
    // A tile showing 118 for a load that lost a sack must not be scannable as a clean tile.
    const { view } = mount(
      <CameraTile
        camera={camera()}
        pointName="Main gate"
        load={load({ id: 1043, status: 'ACTIVE', net_count: 118, count_integrity: SHORT })}
        onOpen={() => {}}
      />,
    )
    expect(view.container.querySelector('.cam-count')).toHaveTextContent('118')
    expect(screen.getByText('total may be short')).toBeInTheDocument()
    expect(view.container.querySelector('.pill--short')).not.toBeNull()
  })

  it('and every one of them is silent on a load whose total is whole', async () => {
    // The half most likely to be broken by an over-eager fix, on the five surfaces that had
    // no render to break. A mark on every load is worth exactly what no mark is worth.
    const whole = detail({ ...RUNNING_SHORT, count_integrity: null })
    fakeApi({
      '/api/sessions': openAndFinished([whole], [load()]),
      '/api/sessions/1043': whole,
      '/api/dashboard/today': dashboard({ loads_running: 1 }),
    })
    mount(<Loads />)
    expect(await screen.findByText('Being loaded now — Main gate')).toBeInTheDocument()
    expect(screen.queryByText(SHORT)).toBeNull()
    expect(screen.queryByText('total may be short')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Finish' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByText(SHORT)).toBeNull()
  })
})

/**
 * A payload with no `count_integrity` at all — round one's F14, round two's M2.
 *
 * `undefined !== null` is true, so `isShort` reached `undefined.trim()` and threw. Round one
 * found this printing an empty pill; the fix for that turned it into a white screen — four
 * screens rendering 0 bytes of body text, because the predicate is now on eight surfaces
 * rather than one. Reachable in a rolling upgrade: this repo ships `sackcount-api:previous`,
 * so the old container answers for as long as it is up.
 *
 * The field is deleted rather than set to `undefined`, because that is what an older API
 * serves and because a fixture that spelled it out could not tell the two apart.
 */
describe('a payload from a server that does not know about this field', () => {
  const withoutTheField = <T,>(row: T): T => {
    const copy = { ...row } as Record<string, unknown>
    delete copy.count_integrity
    return copy as T
  }

  it('renders the loads table and marks nothing, rather than throwing', () => {
    const rows = [withoutTheField(load({ id: 1042 }))]
    const { view } = mount(<LoadTable rows={rows} areas={[area()]} onOpen={() => {}} />)
    expect(view.container.querySelector('.pill--short')).toBeNull()
    // The row is THERE. A caught-and-swallowed render would also have no pill.
    expect(screen.getByText('L-1042')).toBeInTheDocument()
  })

  it("renders the load's own page with its figure, rather than a blank body", async () => {
    fakeApi({ '/api/sessions/1042': withoutTheField(detail({ id: 1042 })) })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
    expect(document.querySelector('.stat-value')).toHaveTextContent('412')
    expect(view.container.querySelector('.short-count')).toBeNull()
    expect(view.container.textContent).not.toContain('weighbridge')
  })

  it('renders the dashboard live card, rather than a blank body', async () => {
    const running = withoutTheField(
      detail({
        id: 1043,
        status: 'ACTIVE',
        area_id: 1,
        started_at: at('07:26'),
        ended_at: null,
        finalized_at: null,
        duration_s: null,
        net_count: 127,
      }),
    )
    fakeApi({
      '/api/sessions': (_body: unknown, search: string) =>
        page(search.includes('ACTIVE') ? [running] : []),
      '/api/sessions/1043': running,
      '/api/dashboard/today': dashboard({ loads_running: 1 }),
    })
    const { view } = mount(<Dashboard />)
    expect(await screen.findByText('sacks on the truck')).toBeInTheDocument()
    expect(view.container.querySelector('.pane')).not.toBeNull()
  })

  it('leaves the count sheet with no caveat line, rather than failing to build', () => {
    const csv = countSheet(withoutTheField(detail({ id: 1042, net_count: 118 })), 'Main gate')
    expect(csv).toContain('final count,118')
    expect(csv).not.toContain('about this count')
  })

  it('and an EMPTY sentence is not a caveat either', () => {
    // Mi1: this guard had no test at all — dropping `.trim() !== ''` survived vitest and
    // tsc. Unreachable from today's `sentence()`, which returns null or words; it is the
    // predicate that eight surfaces read, so what it does with a blank is worth one line.
    expect(isShort(load({ count_integrity: '' }))).toBe(false)
    expect(isShort(load({ count_integrity: '   ' }))).toBe(false)
    expect(isShort(load({ count_integrity: SHORT }))).toBe(true)
    const csv = countSheet(detail({ id: 1042, net_count: 118, count_integrity: '' }), 'Main gate')
    expect(csv).not.toContain('about this count')
  })
})

describe('the count sheet somebody carries to the weighbridge', () => {
  const short = (over = {}) =>
    detail({ id: 1042, count_integrity: SHORT, net_count: 118, loaded_count: 118, ...over })

  it('prints the caveat, above the final count', () => {
    const csv = countSheet(short(), 'Main gate')
    // The reviewer's finding, inverted: the file used to hold `final count,118` and nothing
    // else for a load whose page read "could not be saved… check it against the weighbridge".
    expect(csv).toContain(`about this count,"${SHORT}"`)
    expect(csv.indexOf('about this count')).toBeLessThan(csv.indexOf('final count'))
    expect(csv).toContain('final count,118')
  })

  it('is the server sentence verbatim, not a second wording', () => {
    const csv = countSheet(short(), 'Main gate')
    const line = csv.split('\n').find((row) => row.startsWith('about this count')) as string
    expect(line.slice('about this count,'.length)).toBe(`"${SHORT}"`)
  })

  it('says nothing at all on a load whose total is whole', () => {
    const csv = countSheet(detail({ count_integrity: null }), 'Main gate')
    expect(csv).not.toContain('about this count')
    expect(csv).not.toContain('weighbridge')
  })
})

describe('the review queue distinguishes a wrong total from a red condition', () => {
  const lost = alert({
    id: 9001,
    code: 'SYSTEM',
    severity: 'red',
    session_id: 1042,
    message: 'Event write failed — count unchanged: connection reset by peer',
    banner: 'System error — counts may be affected',
    extra: { fault: 'count_write_failed', event_type: 'LOAD', track_id: 12, attempts: 5 },
  })

  const rowFor = async (rows: unknown[], id: number) => {
    fakeApi({ '/api/alerts': rows, '/api/cameras': [] })
    mount(<Alerts />)
    const message = await screen.findByText(new RegExp(String(id) === '9001' ? 'Event write failed' : 'sent nothing'))
    return message.closest('.row') as HTMLElement
  }

  it('gives a lost count the tone reserved for a wrong number', async () => {
    const row = await rowFor([lost], 9001)
    expect(row.querySelector('.pill--short')).not.toBeNull()
  })

  it('does NOT give a camera outage that tone', async () => {
    // `ui.tsx`: "a tone that means 'wrong number' and is also used for 'needs a look' means
    // neither" — and the queue was giving every red row the wrong-number tone, in the commit
    // that wrote the rule. A camera being down is red and is not a wrong total.
    const row = await rowFor([alert({ id: 7001, severity: 'red' })], 7001)
    expect(row.querySelector('.pill--short')).toBeNull()
    expect(row.querySelector('.pill--alarm')).not.toBeNull()
  })

  it('is still visibly red, so the distinction costs no urgency', () => {
    // Both tones resolve to the danger colour. The separation is about MEANING; softening a
    // real red would be a worse fix than the collapse it replaces.
    expect(css).toMatch(/\.pill--alarm\{color:var\(--danger\)/)
  })

  it('names which sack went missing, and how many attempts failed', async () => {
    const row = await rowFor([lost], 9001)
    // `extra.track_id` and `extra.event_type` had no consumer at all: on the wire, absent
    // from the client type, read by nothing. The event never landed, so this row is the only
    // record that the sack existed.
    expect(row.textContent).toContain('a sack going on, tracked as 12')
    expect(row.textContent).toContain('5 attempts to save it failed')
  })

  it('says a recovered write is recovered, so the queue is not read as eight short loads', async () => {
    const row = await rowFor(
      [{ ...lost, extra: { ...lost.extra, resolved_at: at('07:02') } }],
      9001,
    )
    expect(row.textContent).toContain('no longer short by it')
    expect(row.textContent).not.toContain('total is short by it')
  })

  it('says an unrecovered one is still short', async () => {
    const row = await rowFor([lost], 9001)
    expect(row.textContent).toContain('total is short by it')
  })

  it('recognises a row written before the marker existed, which the load page already did', async () => {
    // Review Mo2. This predicate was `extra.fault` alone while the server's is the marker OR
    // the message prefix, so for the rows the fallback exists for — `extra` NULL, the pilot's
    // own six — the load's page said "At least one sack … see Alerts for what failed and
    // when" and Alerts rendered a generic red SYSTEM row with no mark and no explanation. A
    // sentence that names a screen has to be answerable on that screen.
    const legacy = alert({
      id: 9002,
      code: 'SYSTEM',
      severity: 'red',
      session_id: 1042,
      message: 'Event write failed — count unchanged: connection reset by peer',
      banner: 'System error — counts may be affected',
      extra: null,
    })
    fakeApi({ '/api/alerts': [legacy], '/api/cameras': [] })
    mount(<Alerts />)
    const message = await screen.findByText(/Event write failed/)
    const row = message.closest('.row') as HTMLElement
    expect(row.querySelector('.pill--short')).not.toBeNull()
    expect(row.textContent).toContain('total is short by it')
    // And it still cannot claim to know WHICH sack, because the row does not say.
    expect(row.textContent).not.toContain('tracked as')
  })
})
