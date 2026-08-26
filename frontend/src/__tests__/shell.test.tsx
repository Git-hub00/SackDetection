/**
 * The shell, and getting from one screen to another.
 *
 * The three things in the top right and the four in the rail are on every screen, so they are
 * tested once here rather than per screen. The navigation cases go through the real router:
 * a link that renders but goes nowhere is the failure this catches.
 */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { App } from '../App'
import {
  at,
  camera,
  dashboard,
  detail,
  fakeApi,
  load,
  mount,
  page,
  Refuse,
  site,
  type FakeApi,
} from './harness'

const sessionsRoute =
  (open: unknown[], finished: unknown[] = []) =>
  (_body: unknown, search: string) =>
    page(search.includes('ACTIVE') ? open : finished)

let api: FakeApi

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-skin')
  window.localStorage.clear()
})

const base = (over: Record<string, unknown> = {}) => ({
  '/api/dashboard/today': dashboard({ loads_running: 0 }),
  '/api/sessions': sessionsRoute([], [load()]),
  '/api/sessions/1042': detail(),
  ...over,
})

describe('the rail', () => {
  it('offers the four screens, in two groups', async () => {
    api = fakeApi(base())
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    expect(within(rail).getByText('Counting')).toBeInTheDocument()
    expect(within(rail).getByText('Setup')).toBeInTheDocument()
    const items = [...rail.querySelectorAll('.nav-item')].map((n) => n.textContent?.trim())
    // Four: Dashboard, Cameras, Loads, Settings. There is no dedicated Alerts screen — active
    // conditions surface on FS-602's banner strip on the live view, not a rail tab.
    expect(items?.length).toBe(4)
    // The DESTINATION, not the drawing beside it. These used to assert the glyph — `▤` for
    // Dashboard, `⚙` for Settings — which pinned exactly the thing that was wrong: `▤` and
    // `▦` (Loads) are two block characters that render nearly identically at 13px, so the
    // rail's two most-used entries looked the same and the test called that correct. The
    // icons are drawings now; each is asserted for its own shape below.
    expect(items.some((t) => t === 'Dashboard')).toBe(true)
    expect(items.some((t) => t?.includes('Alerts'))).toBe(false)
    expect(items.some((t) => t === 'Settings')).toBe(true)
    // Two counts: cameras and loads. Dashboard and Settings carry none.
    await waitFor(() => expect(rail.querySelectorAll('.nav-count')).toHaveLength(2))
  })

  it('gives every destination its own drawing, and no two the same', async () => {
    // The defect: two of these were block-fill glyphs that a reader could not tell apart,
    // and Cameras was a plain circle. A drawing per destination is only an improvement if
    // the drawings actually DIFFER, so that is what is asserted rather than their presence.
    api = fakeApi(base())
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    const drawings = [...rail.querySelectorAll('.nav-item .ico svg')].map((n) => n.innerHTML)
    expect(drawings).toHaveLength(4)
    expect(new Set(drawings).size).toBe(4)
  })

  it('lets the rail toggle speak for itself, with no word beside the arrow', async () => {
    // The owner's note: the arrow says "collapse"; printing the word next to it says it
    // twice. The action still has to be named for anybody who cannot see the arrow, and
    // that is what the accessible name is for.
    api = fakeApi(base())
    mount(<App />)
    const toggle = screen.getByRole('button', { name: 'Collapse menu' })
    expect(toggle.textContent?.trim()).toBe('')
    expect(toggle.querySelector('svg')).toBeTruthy()
  })

  it('counts the cameras and the loads beside their names', async () => {
    api = fakeApi(
      base({
        '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide' })],
        '/api/sessions': (_b: unknown, search: string) =>
          search.includes('ACTIVE') ? page([]) : { items: [load()], page: { total: 27, page: 1, per_page: 1 } },
      }),
    )
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement
    await waitFor(() => expect(within(rail).getByText('27')).toBeInTheDocument())
    expect(within(rail).getByText('2')).toBeInTheDocument()
  })

  it('shows no count rather than a zero while the list has not been read', async () => {
    api = fakeApi(base({ '/api/cameras': new Refuse(503, 'the database is not answering') }))
    mount(<App />)
    const cameras = document.querySelector('.rail .nav-item:nth-child(3)') as HTMLElement
    // An installation with no cameras and one whose camera list failed are different things.
    expect(cameras.querySelector('.nav-count')).toBeNull()
  })

  it('marks the screen being looked at, including from a screen below it', async () => {
    api = fakeApi(base({ '/api/cameras': [camera()] }))
    mount(<App />, { route: '/cameras/1' })
    const rail = document.querySelector('.rail') as HTMLElement
    const cameras = within(rail).getByText('Cameras').closest('.nav-item') as HTMLElement
    expect(cameras).toHaveAttribute('aria-current', 'page')
    const dash = within(rail).getByText('Dashboard').closest('.nav-item') as HTMLElement
    expect(dash).not.toHaveAttribute('aria-current')
  })
})

describe('the top right', () => {
  it('is the theme control, then the name with the clock under it, then the initials', async () => {
    api = fakeApi(base())
    mount(<App />)
    const right = document.querySelector('.topbar-right') as HTMLElement
    expect(right.children[0]).toHaveClass('seg')
    expect(await screen.findByText('Sri Lakshmi Rice Mill')).toBeInTheDocument()
    const who = right.querySelector('.who') as HTMLElement
    // The clock is UNDER the name, inside the same button, and the circle is beside them.
    const text = who.querySelector('.who-txt') as HTMLElement
    expect(text.children[0]).toHaveTextContent('Sri Lakshmi Rice Mill')
    expect(text.children[1]).toHaveClass('clock')
    expect(text.children[1].textContent).toMatch(/\d{1,2}:\d{2}/)
    expect(who.querySelector('.avatar')).toHaveTextContent('SL')
  })

  it('says the mill is not named rather than inventing one', async () => {
    api = fakeApi(base({ '/api/site': new Refuse(404, 'no settings row') }))
    mount(<App />)
    expect(await screen.findByText('Not named')).toBeInTheDocument()
    expect(document.querySelector('.avatar')).toHaveTextContent('—')
  })

  it('renames the mill from the circle, and the top bar then shows what was stored', async () => {
    let stored = site()
    api = fakeApi(
      base({
        '/api/site': () => stored,
        'PUT /api/site': (body: Record<string, unknown>) => {
          stored = { ...stored, ...body }
          return stored
        },
      }),
    )
    mount(<App />)
    await userEvent.click(await screen.findByTitle('Click to change the name'))
    const field = document.getElementById('nmIn') as HTMLInputElement
    await userEvent.clear(field)
    await userEvent.type(field, 'Anjaneya Modern Rice Mill')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(screen.getByText('Anjaneya Modern Rice Mill')).toBeInTheDocument())
    // The circle takes its letters from the same name, so the two cannot disagree.
    expect(document.querySelector('.avatar')).toHaveTextContent('AM')
    expect(stored.site_name).toBe('Anjaneya Modern Rice Mill')
  })

  it('will not save an empty name', async () => {
    api = fakeApi(base())
    mount(<App />)
    await userEvent.click(await screen.findByTitle('Click to change the name'))
    await userEvent.clear(document.getElementById('nmIn') as HTMLInputElement)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    // Still open, still nothing written: the circle would have no letters to take.
    expect(document.getElementById('nmIn')).toBeInTheDocument()
    expect(api.calls.some((call) => call.method === 'PUT')).toBe(false)
  })
})

describe('getting about', () => {
  it('lands on the dashboard', async () => {
    api = fakeApi(base())
    mount(<App />)
    expect(await screen.findByRole('heading', { name: 'Dashboard' })).toBeInTheDocument()
  })

  it('goes from the rail to each screen', async () => {
    api = fakeApi(base({ '/api/cameras': [camera()] }))
    mount(<App />)
    const rail = document.querySelector('.rail') as HTMLElement

    await userEvent.click(within(rail).getByText('Cameras'))
    expect(await screen.findByRole('heading', { name: 'Cameras' })).toBeInTheDocument()

    await userEvent.click(within(rail).getByText('Loads'))
    expect(await screen.findByRole('heading', { name: 'Loads' })).toBeInTheDocument()

    await userEvent.click(within(rail).getByText('Settings'))
    expect(await screen.findByRole('heading', { name: 'Settings' })).toBeInTheDocument()
  })

  it('opens a load from a row on the dashboard', async () => {
    api = fakeApi(base())
    mount(<App />)
    await userEvent.click(await screen.findByText('L-1042'))
    // The load's own page, reached by clicking the row.
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
    expect(screen.getByText('Main gate · 06:12')).toBeInTheDocument()
  })

  it('opens a camera from a tile, and comes back', async () => {
    api = fakeApi(base({ '/api/cameras': [camera()] }))
    mount(<App />, { route: '/cameras' })
    await userEvent.click(await screen.findByText('Main gate — loading side'))
    expect(await screen.findByText('This camera')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '← All cameras' }))
    expect(
      await screen.findByText('Click a camera to open it, choose what to count, and start a load'),
    ).toBeInTheDocument()
  })

  it('says a screen does not exist rather than showing an empty one', async () => {
    api = fakeApi(base())
    mount(<App />, { route: '/nowhere' })
    expect(await screen.findByText('That screen does not exist.')).toBeInTheDocument()
  })
})

/**
 * A load has to be reachable without a mouse.
 *
 * The rail is real anchors and the camera tiles are real buttons, so the pattern was understood;
 * the tables were missed. A row that only answers to a click is a row a keyboard user cannot
 * open at all — measured before this: eleven tab stops on /loads, wrapping without ever reaching
 * one.
 */
describe('reaching a load from the keyboard', () => {
  it('tabs from the filters onto the first load and opens it with Enter', async () => {
    api = fakeApi(base({ '/api/sessions': sessionsRoute([], [load()]) }))
    mount(<App />, { route: '/loads' })
    const reference = await screen.findByRole('link', { name: 'L-1042' })
    expect(reference).toHaveAttribute('href', '/loads/1042')

    // The control immediately before the table in the DOM, then one tab.
    const point = screen.getByLabelText('Which loading point')
    point.focus()
    await userEvent.tab()
    expect(document.activeElement).toBe(reference)

    await userEvent.keyboard('{Enter}')
    // The load's own page, opened without a pointer.
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
  })

  it('gives a past load at a camera the same treatment', async () => {
    api = fakeApi(
      base({
        '/api/cameras': [camera()],
        '/api/sessions': sessionsRoute([], [load()]),
      }),
    )
    mount(<App />, { route: '/cameras/1' })
    const link = await screen.findByRole('link', { name: /Today 06:12/ })
    expect(link).toHaveAttribute('href', '/loads/1042')
    link.focus()
    await userEvent.keyboard('{Enter}')
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
  })

  it('still opens a load on a click anywhere in the row', async () => {
    api = fakeApi(base({ '/api/sessions': sessionsRoute([], [load()]) }))
    mount(<App />, { route: '/loads' })
    // The row stays a convenience for a mouse: the link did not replace it.
    const row = (await screen.findByRole('link', { name: 'L-1042' })).closest('tr') as HTMLElement
    await userEvent.click(within(row).getByText('38 min'))
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
  })
})

describe('starting and finishing a load, from the dashboard', () => {
  it('starts one at an idle point and lands on the camera counting it', async () => {
    const started = detail({
      id: 1043,
      status: 'ACTIVE',
      started_at: at('09:04'),
      ended_at: null,
      duration_s: null,
      loaded_count: 0,
      removed_count: 0,
      net_count: 0,
      mode: 'MANUAL',
    })
    let open: unknown[] = []
    api = fakeApi(
      base({
        '/api/cameras': [camera()],
        '/api/sessions': (_b: unknown, search: string) =>
          page(search.includes('ACTIVE') ? open : [load()]),
        '/api/sessions/1043': started,
        'POST /api/areas/1/loads': () => {
          open = [started]
          return started
        },
      }),
    )
    mount(<App />)
    await userEvent.click(await screen.findByRole('button', { name: 'Start a load' }))
    expect(screen.getByText(/Loading point:/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Start counting' }))

    // The camera screen, showing the load that is now open.
    expect(await screen.findByText('Loading now · started 09:04')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Counting started at Main gate')
    // A load that has counted nothing yet says 0, because 0 is what was counted — this is
    // the one place a zero is a measurement rather than a gap.
    expect(screen.getByText('Sacks on the truck').nextElementSibling).toHaveTextContent('0')
  })

  it('says why a load could not be started, in the words the server used', async () => {
    api = fakeApi(
      base({
        '/api/cameras': [camera()],
        'POST /api/areas/1/loads': new Refuse(409, 'a load is already open at this loading point'),
      }),
    )
    mount(<App />)
    await userEvent.click(await screen.findByRole('button', { name: 'Start a load' }))
    await userEvent.click(screen.getByRole('button', { name: 'Start counting' }))
    // The box stays open with the reason in it: closing it and dropping a toast would leave
    // the operator looking at an unchanged screen with no idea whether the load started.
    expect(await screen.findByText('a load is already open at this loading point')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start counting' })).toBeInTheDocument()
  })

  it('finishes a load and shows the saved count on its own page', async () => {
    const running = detail({
      id: 1043,
      status: 'ACTIVE',
      started_at: at('07:26'),
      ended_at: null,
      duration_s: null,
      loaded_count: 128,
      removed_count: 1,
      net_count: 127,
    })
    let open: unknown[] = [running]
    let finished = running
    api = fakeApi(
      base({
        '/api/cameras': [camera()],
        '/api/dashboard/today': dashboard(),
        '/api/sessions': (_b: unknown, search: string) =>
          page(search.includes('ACTIVE') ? open : [load()]),
        '/api/sessions/1043': () => finished,
        'POST /api/sessions/1043/end': () => {
          open = []
          finished = detail({
            ...running,
            status: 'COMPLETED',
            ended_at: at('08:04'),
            duration_s: 38 * 60,
          })
          // What the write echoes is deliberately wrong here, because it has been wrong in
          // real life: `/end` has returned `final_count: 0` for a load that counted. The
          // screen must show the load as a READ reports it, so a zero echoed by the write
          // cannot reach a truck that was just filled.
          return { ...finished, final_count: 0, net_count: 0, loaded_count: 0 }
        },
      }),
    )
    mount(<App />)
    await userEvent.click(await screen.findByRole('button', { name: 'Finish this load' }))
    expect(screen.getByText(/Finish this load and save the count\?/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Finish and save' }))

    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
    // 127 from the read, not the 0 the write echoed.
    expect(document.querySelector('.stat-value')).toHaveTextContent('127')
    expect(screen.getByRole('status')).toHaveTextContent('Main gate · 07:26 finished — 127 sacks saved')
    expect(screen.getByText('38 min', { selector: '.stat-value' })).toBeInTheDocument()
  })
})

describe('what the shell never shows', () => {
  it('has no storage badge and no model name', async () => {
    api = fakeApi(base())
    const { view } = mount(<App />)
    await screen.findByRole('heading', { name: 'Dashboard' })
    const words = (view.container.textContent ?? '').toLowerCase()
    // The withdrawn interface, and it is still withdrawn: the detector picker, every
    // accuracy figure, the bring-up warning, the calibration editor and the storage meter
    // were taken out of the UI on instruction (see `docs/release-notes.md`), and this is
    // what stops one of them coming back through a neighbouring change.
    //
    // `alert` USED TO BE ON THIS LIST and is not any more. It was never a withdrawn
    // feature: FS-601's alert row survived SAC-57 explicitly ("The alert ROW stays, and
    // this is deliberate"), the queue is FS-604 and the rail item is FS-701's screen 5.
    // It was on the list because at the time nothing in `src/` fetched `/api/alerts` at
    // all — so this assertion was describing an absence rather than protecting a decision,
    // and it would have failed the moment the missing consumer was written. Which it did.
    for (const banned of ['model', 'accuracy', 'bring-up', 'calibrat', 'storage'])
      expect(words).not.toContain(banned)
    // FS-602's strip is `role="status"`, deliberately not `role="alert"`: a banner that
    // persists for as long as a condition is true must not interrupt a screen reader
    // mid-sentence every time the list is re-read.
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
  })

  it('says nothing about alerts when there are none', async () => {
    // The other half of the assertion that was removed above, kept as its own test rather
    // than lost with it. A quiet mill must not gain a banner or a badge with a message in it.
    // FS-602's active banner strip is the only alert surface in the shell — there is no
    // dedicated Alerts tab — so with nothing active there is nothing about alerts on screen.
    api = fakeApi(base({ '/api/alerts': [] }))
    const { view } = mount(<App />)
    await screen.findByRole('heading', { name: 'Dashboard' })
    expect(view.container.querySelector('.banners')).toBeNull()
    expect(view.container.querySelector('.banner')).toBeNull()
    const rail = document.querySelector('.rail') as HTMLElement
    // No rail link leads to a dedicated alerts screen: the tab was removed.
    expect(within(rail).queryByRole('link', { name: /Alerts/ })).toBeNull()
  })
})

describe('the collapsible rail (SAC-116)', () => {
  const rail = () => document.querySelector('.rail') as HTMLElement
  const toggle = () => screen.getByRole('button', { name: /collapse menu|expand menu/i })

  it('starts expanded, and collapsing narrows the rail', async () => {
    api = fakeApi(base())
    mount(<App />)

    // Fail-before: the rail is open, and the control says so.
    expect(rail().classList.contains('collapsed')).toBe(false)
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')

    await userEvent.click(toggle())

    // Pass-after: the <nav> AND the grid that sizes it both change. Asserting only the class
    // on the nav would pass while the column kept its old width — which is the entire point
    // of the feature, so both are checked.
    expect(rail().classList.contains('collapsed')).toBe(true)
    expect(document.querySelector('.body')).toHaveClass('rail-is-collapsed')
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')

    // And it goes back.
    await userEvent.click(toggle())
    expect(rail().classList.contains('collapsed')).toBe(false)
  })

  it('collapsing loses no destination — every screen is still named and still navigates', async () => {
    api = fakeApi(base({ '/api/cameras': [camera()] }))
    mount(<App />)
    await userEvent.click(toggle())

    // The accessible name survives the label being hidden: this is what a screen-reader user
    // and a hovering mouse have left once the text is not painted.
    for (const label of ['Dashboard', 'Cameras', 'Loads', 'Settings']) {
      // A leading-name match, because Cameras and Loads carry their count in the name too.
      expect(within(rail()).getByRole('link', { name: new RegExp(`^${label}`) })).toBeInTheDocument()
    }

    // A rail that renders but navigates nowhere is the failure the rest of this file exists
    // to catch; collapsing must not introduce it.
    await userEvent.click(within(rail()).getByRole('link', { name: /^Cameras/ }))
    await waitFor(() =>
      expect(within(rail()).getByRole('link', { name: /^Cameras/ })).toHaveAttribute(
        'aria-current',
        'page',
      ),
    )
  })

  it('remembers the choice across a reload', async () => {
    api = fakeApi(base())
    const first = mount(<App />)
    await userEvent.click(toggle())
    expect(window.localStorage.getItem('rail-collapsed')).toBe('1')

    // Remount from the stored value, which is what a browser reload does.
    first.view.unmount()
    api = fakeApi(base())
    mount(<App />)
    expect(rail().classList.contains('collapsed')).toBe(true)
  })

  it('a localStorage that throws costs the preference, not the shell', async () => {
    // A private window, and a browser with site data blocked, THROW here rather than
    // returning null — so an unguarded read takes the whole shell down on first paint.
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('site data blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('site data blocked')
    })
    api = fakeApi(base())
    mount(<App />)

    // It renders, expanded — the state every destination is visible in — and still toggles.
    expect(rail().classList.contains('collapsed')).toBe(false)
    await userEvent.click(toggle())
    expect(rail().classList.contains('collapsed')).toBe(true)
  })

  it('a screen reader is told the count, not just the destination', async () => {
    // `aria-label` OVERRIDES the element's contents in the accessible-name computation, so
    // naming an item with the bare word silently drops the count a sighted user reads beside
    // it — in the EXPANDED rail as much as the collapsed one. This is the regression that
    // labelling for the collapsed state introduced, and it is why the count is in the name.
    api = fakeApi(base({ '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate' })] }))
    mount(<App />)
    await waitFor(() =>
      expect(within(rail()).getByRole('link', { name: 'Cameras, 2' })).toBeInTheDocument(),
    )
    // Still true once collapsed — the name is what is left when the text is not painted.
    await userEvent.click(toggle())
    expect(within(rail()).getByRole('link', { name: 'Cameras, 2' })).toBeInTheDocument()
    // An item with no count is named by its word alone, not "Dashboard, undefined".
    expect(within(rail()).getByRole('link', { name: 'Dashboard' })).toBeInTheDocument()
  })
})
