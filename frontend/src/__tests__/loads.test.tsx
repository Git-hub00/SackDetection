/**
 * The Loads screen and one load's own page.
 *
 * The load page is where a figure gets defended, so these tests are about what it must never
 * do: hide what was counted behind a correction, print a rate it did not measure, claim a
 * duration it does not have, or draw a chart out of nothing.
 */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { SessionDetail } from '../api/client'
import { LoadDetail, PACE_CHART_HEIGHT, paceAbsence, paceBars } from '../pages/LoadDetail'
import { Loads } from '../pages/Loads'
import {
  area,
  at,
  camera,
  detail,
  fakeApi,
  Hang,
  load,
  mount,
  page,
  reconciled,
  tally,
  Refuse,
  type FakeApi,
} from './harness'

const sessionsRoute =
  (open: unknown[], finished: unknown[] = []) =>
  (_body: unknown, search: string) =>
    page(search.includes('ACTIVE') ? open : finished)

const event = (id: number, ts: string, type: 'LOAD' | 'REMOVE' = 'LOAD') => ({
  id,
  camera_id: 1,
  track_id: id,
  vehicle_label: 'Truck',
  type,
  source: 'PRIMARY',
  ts,
  confidence: 0.9,
  evidence_asset_id: null,
  video_ts: null,
})

let api: FakeApi

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
})

describe('the harness answers final_count the way the server does', () => {
  // F8. The harness's `final_count` is the SERVER's ranking restated in a fixture, and it
  // was unpinned: reverting it to three ranks broke no test, while the bug it fixed — a
  // reconciled load rendering 40 in the headline beside "42 put on" — was found by eye.
  // A fixture that silently disagrees with the API teaches every test above it the wrong
  // shape, so the ranking itself is asserted here.
  it('prefers a correction, then the reconciliation, then the highest tally, then the net', () => {
    const cameras = [tally({ camera_id: 1, camera_name: 'A', net_count: 40, is_highest: true })]
    const con = { count: 40, gap: 3, agree: false, note: '3 apart.' }
    const rec = reconciled({ net: 42 })

    expect(detail({ net_count: 77 }).final_count).toBe(77)
    expect(detail({ net_count: 77, per_camera: cameras, consolidated: con }).final_count).toBe(40)
    expect(
      detail({ net_count: 77, per_camera: cameras, consolidated: con, reconciled: rec })
        .final_count,
    ).toBe(42)
    expect(
      detail({
        net_count: 77,
        per_camera: cameras,
        consolidated: con,
        reconciled: rec,
        corrected_net: 41,
      }).final_count,
    ).toBe(41)
  })
})

describe('the loads table', () => {
  /**
   * The columns, asserted as a list, so a change to them is a decision and not a drift.
   *
   * There is no People column: the multi-category count (people/vehicles/animals) was
   * removed from the product and the table shows sacks only.
   *
   * Asserted on the full ordered list rather than `queryByText('People')` being null,
   * because that weaker form passes just as happily if the whole table failed to render.
   */
  it('shows these columns and no others — no People', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([], [load({ id: 1042 })]) })
    mount(<Loads />)
    await screen.findByText('L-1042')
    const headers = [...document.querySelectorAll('table.tbl thead th')].map((th) =>
      (th.textContent || '').trim(),
    )
    // Every column is named, the last one included: it carries the Finished/Counting pill,
    // which is the value an operator scans the table FOR, and it used to sit under a blank
    // heading. "Day" and "Duration" rather than "When" and "How long" — the shorter words
    // are what the people using this call them.
    expect(headers).toEqual(['Load', 'Loading point', 'Day', 'Duration', 'Sacks', 'Status'])
    // The body must match the head, or the pill lands under the wrong heading.
    const cells = document.querySelectorAll('table.tbl tbody tr:first-child td')
    expect(cells).toHaveLength(headers.length)
  })

  it('lists the loads with the figure a mill would quote', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Godown 2 dock' })],
      '/api/sessions': sessionsRoute([], [
        load({ id: 1042 }),
        load({ id: 1041, area_id: 2, net_count: 568, loaded_count: 568, removed_count: 0 }),
      ]),
    })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    const rows = view.container.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(within(rows[1] as HTMLElement).getByText('Godown 2 dock')).toBeInTheDocument()
    expect(within(rows[1] as HTMLElement).getByText('568')).toBeInTheDocument()
    // The footer totals what is on screen, so the table and its total cannot disagree.
    expect(screen.getByText('980')).toBeInTheDocument() // 412 + 568
    expect(screen.getByText('sacks in total')).toBeInTheDocument()
  })

  it('shows a corrected load at its corrected figure, marked as corrected', async () => {
    api = fakeApi({
      '/api/sessions': sessionsRoute([], [load({ corrected_net: 414 })]),
    })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    const row = view.container.querySelector('tbody tr') as HTMLElement
    expect(within(row).getByText('414')).toBeInTheDocument()
    expect(within(row).getByText('corrected')).toBeInTheDocument()
    // SAC-119 instance 9. The badge used to read `Counted 412, corrected`, taken from
    // `countedByCameras` — which on a LIST payload finds no `per_camera`, no `consolidated`
    // and no `reconciled` and falls through to `net_count`. On a two-camera load that is the
    // SUM of both cameras' events: "Counted 77" for a truck that took 40. The row has no
    // evidence for a camera figure, so it names none and points at the page that does.
    expect(
      within(row).getByTitle('Corrected by hand. Open the load to see what the cameras counted.'),
    ).toBeInTheDocument()
    expect(within(row).queryByTitle(/Counted \d/)).toBeNull()
  })

  it("shows the server's resolved figure, never one re-derived here", async () => {
    // Both cameras' events land in `net_count`, so a two-camera load's session net can be
    // nearly double the truck's real count. The server resolves the load to the higher
    // camera's tally. If the table re-derived anything of its own, this row would read 813
    // while the load's own page read 409 — two numbers for one load, which is the fault the
    // server-side figure exists to prevent.
    api = fakeApi({
      '/api/sessions': sessionsRoute([], [{ ...load({ net_count: 813 }), final_count: 409 }]),
      '/api/sessions/1042': { ...detail({ net_count: 813 }), final_count: 409 },
    })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    const row = view.container.querySelector('tbody tr') as HTMLElement
    expect(within(row).getByText('409')).toBeInTheDocument()
    expect(within(row).queryByText('813')).toBeNull()
    // …and the footer totals the same figure, so the table and its total cannot disagree.
    const footer = view.container.querySelector('.card > .card-body') as HTMLElement
    expect(within(footer).getByText('409')).toBeInTheDocument()
  })

  it('says a load has no recorded duration rather than showing 0 min', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([], [load({ duration_s: null })]) })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    const row = view.container.querySelector('tbody tr') as HTMLElement
    expect(within(row).getByText('not recorded')).toBeInTheDocument()
    expect(within(row).queryByText('0 min')).toBeNull()
  })

  it('filters by what was typed, and says how many are shown', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Godown 2 dock' })],
      '/api/sessions': sessionsRoute([], [
        load({ id: 1042, area_id: 1 }),
        load({ id: 1041, area_id: 2 }),
      ]),
    })
    mount(<Loads />)
    await screen.findByText('L-1042')
    expect(screen.getByText('2')).toBeInTheDocument()

    await userEvent.type(screen.getByLabelText('Search loads'), 'godown')
    await waitFor(() => expect(screen.queryByText('L-1042')).toBeNull())
    expect(screen.getByText('L-1041')).toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
  })

  it('says nothing matched rather than showing an empty table', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([], [load()]) })
    mount(<Loads />)
    await screen.findByText('L-1042')
    await userEvent.type(screen.getByLabelText('Search loads'), 'nothing like this')
    expect(await screen.findByText('No loads match what you searched for.')).toBeInTheDocument()
  })

  it('filters to one day when a day chip is pressed', async () => {
    api = fakeApi({
      '/api/sessions': sessionsRoute([], [
        load({ id: 1042, started_at: at('06:12', 0), ended_at: at('06:50', 0) }),
        load({ id: 1030, started_at: at('20:10', 1), ended_at: at('20:52', 1) }),
      ]),
    })
    mount(<Loads />)
    await screen.findByText('L-1030')
    await userEvent.click(screen.getByRole('button', { name: 'Today' }))
    await waitFor(() => expect(screen.queryByText('L-1030')).toBeNull())
    expect(screen.getByText('L-1042')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Today' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('puts the load being counted now above the table, with what it has so far', async () => {
    const running = detail({
      id: 1043,
      status: 'ACTIVE',
      started_at: at('07:26'),
      ended_at: null,
      duration_s: null,
      net_count: 127,
      loaded_count: 128,
    })
    api = fakeApi({
      '/api/sessions': sessionsRoute([running], [load()]),
      '/api/sessions/1043': running,
    })
    mount(<Loads />)
    expect(await screen.findByText('Being loaded now — Main gate')).toBeInTheDocument()
    expect(screen.getByText(/sacks so far · started 07:26/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Finish' })).toBeInTheDocument()
  })
})

/**
 * A ledger that cannot be read must not present as an empty one.
 *
 * "0 loads shown · 0 sacks in total" is a claim about the mill's day. On a failed read it is a
 * confident, wrong claim — and contract §6.1 exists for exactly this: an unknown figure is never
 * rendered as 0.
 */
describe('when the loads cannot be read', () => {
  it('says why instead of showing an empty ledger', async () => {
    api = fakeApi({ '/api/sessions': new Refuse(500, 'the query timed out') })
    mount(<Loads />)
    // Once, where the rows would have been — not twice, and not under a summary.
    expect(
      await screen.findAllByText('The loads could not be read: the query timed out'),
    ).toHaveLength(1)
    expect(screen.queryByText('loads shown')).toBeNull()
    expect(screen.queryByText('sacks in total')).toBeNull()
    expect(screen.queryByText('No loads match what you searched for.')).toBeNull()
  })

  it('keeps the rows it has, with the reason above them, when a refresh fails', async () => {
    // Rule for a reload of the SAME question: stale with a warning beats blank. The rows are
    // still the last true answer, and the line above them says they may be behind.
    const running = detail({
      id: 1043,
      status: 'ACTIVE',
      started_at: at('07:26'),
      ended_at: null,
      duration_s: null,
      net_count: 127,
    })
    let open: unknown[] = [running]
    let failFinished = false
    api = fakeApi({
      '/api/sessions': (_b: unknown, search: string) => {
        if (search.includes('ACTIVE')) return page(open)
        return failFinished ? new Refuse(503, 'the API is restarting') : page([load()])
      },
      '/api/sessions/1043': running,
      'POST /api/sessions/1043/end': () => {
        // Finishing re-reads the finished loads, and that read is the one that fails.
        open = []
        failFinished = true
        return { ...running, status: 'COMPLETED' }
      },
    })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    expect(screen.getByText('loads shown')).toBeInTheDocument()

    await userEvent.click(await screen.findByRole('button', { name: 'Finish' }))
    await userEvent.click(screen.getByRole('button', { name: 'Finish and save' }))

    await waitFor(() =>
      expect(screen.getByText('The loads could not be read: the API is restarting')).toBeInTheDocument(),
    )
    // The row it already had is still on screen…
    expect(screen.getByText('L-1042')).toBeInTheDocument()
    // …and the reason is above the table, not below a summary the reader has already believed.
    const reason = screen.getByText('The loads could not be read: the API is restarting')
    const table = view.container.querySelector('.table-scroll') as HTMLElement
    expect(reason.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says it is still reading while the request hangs', async () => {
    api = fakeApi({ '/api/sessions': new Hang() })
    mount(<Loads />)
    expect(await screen.findByText('Reading the loads…')).toBeInTheDocument()
    expect(screen.queryByText('loads shown')).toBeNull()
    expect(screen.queryByText('No loads match what you searched for.')).toBeNull()
  })

  it('shows the totals, and the empty sentence, once it really has read them', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([], []) })
    mount(<Loads />)
    expect(await screen.findByText('No loads match what you searched for.')).toBeInTheDocument()
    expect(screen.getByText('loads shown')).toBeInTheDocument()
    // Zero is a measurement here: the read succeeded and there are none.
    expect(screen.getAllByText('0')).toHaveLength(2)
  })
})

describe("one load's page", () => {
  const single = detail({
    events: [event(1, at('06:13')), event(2, at('06:20')), event(3, at('06:45'), 'REMOVE')],
  })

  it('gives the count, then how it was reached', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('412')
    expect(screen.getByText('415 put on, 3 taken off again')).toBeInTheDocument()
    expect(screen.getByText('Main gate · 06:12')).toBeInTheDocument()
    expect(screen.getAllByText('38 min')).toHaveLength(2) // the figure, and the Details row
    expect(screen.getByText('10.8')).toBeInTheDocument() // 412 sacks over 38 min
  })

  it('keeps the counted figure beside a correction, with who changed it and why', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        corrected_net: 414,
        corrections: [
          {
            id: 3,
            original_net: 412,
            corrected_net: 414,
            reason: 'A sack was missed at the start — counted by hand with the driver',
            evidence_ref: null,
            actor: 'Sri Lakshmi Rice Mill',
            created_at: at('07:31'),
          },
        ],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    // The headline is the corrected figure…
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('414')
    // …and what was counted is right beside it, not replaced by it. A silent edit would make
    // the count unfalsifiable: nobody could tell a corrected 414 from a counted 414.
    const note = view.container.querySelector('.stat-note') as HTMLElement
    expect(note).toHaveTextContent('Counted 412')
    expect(note).toHaveTextContent('corrected to 414')
    expect(note).toHaveTextContent('by Sri Lakshmi Rice Mill at 07:31')
    expect(note).toHaveTextContent('A sack was missed at the start — counted by hand with the driver')
    expect(screen.getByRole('button', { name: 'Change the correction' })).toBeInTheDocument()
  })

  it('marks the highest camera as the load’s figure and names the gap', async () => {
    // Events on BOTH cameras: without them each camera's build-up chart is correctly
    // withheld (there is nothing to draw) and this test would be measuring the empty state.
    const base = new Date('2026-08-26T06:12:00Z').getTime()
    const evs = [
      ...Array.from({ length: 6 }, (_, i) => ({
        id: 100 + i, camera_id: 1, track_id: i, vehicle_label: 'v', type: 'LOAD' as const,
        source: 'LIVE', ts: new Date(base + i * 60_000).toISOString(), confidence: 0.9,
        evidence_asset_id: null, video_ts: null,
      })),
      // Five of camera 1's six matched within the window; the sixth is camera 1's alone.
      ...Array.from({ length: 5 }, (_, i) => ({
        id: 200 + i, camera_id: 2, track_id: i, vehicle_label: 'v', type: 'LOAD' as const,
        source: 'LIVE', ts: new Date(base + i * 60_000 + 200).toISOString(), confidence: 0.9,
        evidence_asset_id: null, video_ts: null,
      })),
    ]
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        net_count: 404,
        events: evs,
        per_camera: [
          tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 409, is_highest: true }),
          tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 404, is_highest: false }),
        ],
        consolidated: {
          count: 409,
          gap: 5,
          agree: false,
          note: '5 apart. Using the higher: a camera misses a sack, it does not invent one.',
        },
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How each camera counted')
    // The load's figure is the higher of the two, and the screen says which one that is.
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('409')
    // Each camera's own count now sits beside the load's figure at the top of the screen,
    // rather than only inside a card further down.
    const stats = [...view.container.querySelectorAll('.stat')].map((n) => n.textContent || '')
    expect(stats.some((t) => t.includes('Main gate — loading side') && t.includes('409'))).toBe(true)
    expect(stats.some((t) => t.includes('Main gate — wide') && t.includes('404'))).toBe(true)
    // Each camera gets its own build-up chart, so the two read against each other over one
    // time span rather than as two totals side by side.
    expect(view.container.querySelectorAll('.spark').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('5 apart')).toBeInTheDocument()
    // Retargeted 2026-08-31. This used to pin the positive branch of the "agree on" footer
    // against the "nothing was corroborated" one; the owner had both clauses removed, so
    // asserting the absence of either passed over an empty set and could not fail. What
    // SURVIVES the removal is the shading and its one-line key, and that is what is pinned:
    // coloured bars whose key stopped rendering is the readable regression left here.
    expect(view.container.textContent).toContain('Highlighted bars include sacks only one camera saw.')
  })

  it('does not print a sacks-a-minute rate for a load two cameras watched', async () => {
    // A rate is a count over a duration. On a cross-checked load the count is reconciled
    // across cameras while the duration belongs to the load, so the quotient describes
    // neither camera and is not a pace anybody could observe at the bay.
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        net_count: 404,
        per_camera: [
          tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 409, is_highest: true }),
          tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 404, is_highest: false }),
        ],
        consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How each camera counted')
    expect(screen.queryByText('Sacks a minute')).not.toBeInTheDocument()
  })

  it('still prints the rate for a load one camera watched', async () => {
    // The rate is meaningful there, and removing it everywhere would have been a loss.
    api = fakeApi({ '/api/sessions/1042': detail({ ...single, net_count: 404 }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks a minute')
  })

  it('leads with the figure the server resolved, whatever the session net says', async () => {
    api = fakeApi({
      '/api/sessions/1042': {
        ...detail({
          ...single,
          net_count: 813,
          per_camera: [
            tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 409, is_highest: true }),
            tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 404, is_highest: false }),
          ],
          consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
        }),
        final_count: 409,
      },
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('409')
    // "Counted" is what the CAMERAS counted — the winning camera's net. The session column is
    // the sum of both cameras' events, and printing it here read as though 404 sacks came back
    // off a truck nothing came off.
    expect(screen.getByText('Counted').nextElementSibling).toHaveTextContent('409')
    // 813 is not a fact about this truck, so it is nowhere on the page.
    expect(view.container.textContent).not.toContain('813')
  })

  it('says nothing about cameras when only one counted', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    // A cross-check panel listing one camera implies a comparison that never happened.
    expect(screen.queryByText(/Counted by/)).toBeNull()
    expect(screen.queryByText(/they agree/)).toBeNull()
  })

  it('says the rate is not known when the duration was never recorded', async () => {
    api = fakeApi({ '/api/sessions/1042': detail({ ...single, duration_s: null, ended_at: null }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks a minute')
    const rate = screen.getByText('Sacks a minute').closest('.stat') as HTMLElement
    expect(within(rate).getByText('not known')).toBeInTheDocument()
    // Dividing by a duration nobody recorded would print a rate nobody measured.
    expect(within(rate).queryByText('0.0')).toBeNull()
  })

  it('offers no clip when no video was kept, and says why', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    const button = await screen.findByRole('button', { name: /Download clip/ })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', 'No video was kept for this load')
  })

  it('links to the clip that was kept', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        media: [
          {
            id: 55,
            kind: 'ANNOTATED',
            size_bytes: 1024,
            path: 'media/1042/annotated.mp4',
            camera_id: 1,
            ts_start: at('06:12'),
            ts_end: at('06:50'),
            retention_until: null,
          },
        ],
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    const link = await screen.findByRole('link', { name: /Download clip/ })
    expect(link).toHaveAttribute('href', '/api/media/55')
  })

  it('has no "what happened" timeline', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect((view.container.textContent ?? '').toLowerCase()).not.toContain('what happened')
    expect(view.container.querySelector('.tl')).toBeNull()
  })

  it('records a correction and shows the load as the server then reports it', async () => {
    let stored = detail({ ...single })
    api = fakeApi({
      '/api/sessions/1042': () => stored,
      'POST /api/sessions/1042/corrections': (body: { corrected_net: number; reason: string }) => {
        const to = (body as { corrected_net: number }).corrected_net
        // The server re-resolves the load's figure when a correction lands — that is the
        // whole point of the correction outranking the cameras.
        stored = {
          ...stored,
          corrected_net: to,
          final_count: to,
          corrections: [
            {
              id: 1,
              original_net: 412,
              corrected_net: to,
              reason: (body as { reason: string }).reason,
              evidence_ref: null,
              actor: 'Sri Lakshmi Rice Mill',
              created_at: at('07:31'),
            },
          ],
        }
        return stored.corrections[0]
      },
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Correct this count' }))
    const field = screen.getByLabelText('The right number of sacks')
    await userEvent.clear(field)
    await userEvent.type(field, '414')
    await userEvent.selectOptions(screen.getByLabelText('Why it is being changed'), 'Checked against the gate register')
    await userEvent.click(screen.getByRole('button', { name: 'Save the correction' }))

    await waitFor(() =>
      expect(view.container.querySelector('.stat-value')).toHaveTextContent('414'),
    )
    expect(screen.getByRole('status')).toHaveTextContent('corrected: 412 → 414')
    expect(view.container.querySelector('.stat-note')).toHaveTextContent('Counted 412')
  })

  it('corrects against the load’s figure, never against the sum of its cameras', async () => {
    // 40 and 37 seen, so the session net is 77 and the load is 40. Offering 77 here would
    // invite a correction to a number no camera saw — and the operator is about to type over
    // whatever this box shows.
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        net_count: 77,
        loaded_count: 77,
        removed_count: 0,
        per_camera: [
          tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 40, is_highest: true }),
          tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 37, is_highest: false }),
        ],
        consolidated: { count: 40, gap: 3, agree: false, note: '3 apart.' },
      }),
      'POST /api/sessions/1042/corrections': (body: { corrected_net: number }) => ({
        id: 1,
        original_net: 40,
        corrected_net: body.corrected_net,
        reason: 'Checked against the gate register',
        evidence_ref: null,
        actor: 'Sri Lakshmi Rice Mill',
        created_at: at('07:31'),
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Correct this count' }))

    const field = screen.getByLabelText('The right number of sacks') as HTMLInputElement
    expect(field).toHaveValue(40)
    expect(field).not.toHaveValue(77)
    const box = field.closest('.modal') as HTMLElement
    expect(within(box).getByText('40')).toBeInTheDocument()
    expect(within(box).queryByText('77')).toBeNull()
    // …and it says which of the two cameras' figures that is.
    expect(within(box).getByText('the higher of 40 and 37')).toBeInTheDocument()
  })

  it('records nothing when the "correction" is the number that was counted', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Correct this count' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save the correction' }))
    // A "correction" that changes nothing would put a corrected badge on a load that was
    // right all along.
    expect(screen.getByRole('status')).toHaveTextContent('Left as counted — nothing changed')
    expect(api.calls.some((call) => call.path.endsWith('/corrections'))).toBe(false)
  })
})

/**
 * What the count covers, where it does not cover the whole load.
 *
 * These are facts about what was watched, not judgements about how good the counting is — the
 * same category as the timestamp on a live count, and the opposite category to the accuracy
 * caveats the product owner banned. A load with a footage gap presenting as an ordinary load is
 * the same failure as a frozen count presenting as live.
 */
/**
 * Two cameras, and the sentence about how the truck got to its count.
 *
 * The session columns are the SUM of both cameras' events, so on a cross-checked load they
 * cannot describe one truck: 77 put on for a truck that took 40, printed under a headline of 40,
 * asserts that 37 sacks came back off a truck nothing came off. The figures that make the
 * sentence true are the winning camera's own.
 *
 * Every fixture here keeps the session pair and the camera pair DIFFERENT, and one gives the
 * winning camera real removals so "this camera's removed" is distinguishable from both the
 * session figure and a hardcoded 0.
 */
describe('a load lists every camera attached to it, even one that counted nothing', () => {
  // The real camera counted 6; the phone (id 2) was set to count at the same point but saw
  // nothing, so the server left it out of `per_camera`. Both belong on the finished load.
  const attachedCams = [
    camera({ id: 1, area_id: 1, name: 'Main gate — loading side', counts_sacks: true }),
    camera({ id: 2, area_id: 1, name: 'Mobile — phone', counts_sacks: true, is_primary: false }),
  ]
  const loadOfSix = detail({
    area_id: 1,
    net_count: 6,
    loaded_count: 6,
    removed_count: 0,
    events: [1, 2, 3, 4, 5, 6].map((i) => event(i, at(`06:1${i}`))),
    per_camera: [
      tally({
        camera_id: 1,
        camera_name: 'Main gate — loading side',
        net_count: 6,
        loaded_count: 6,
        is_highest: true,
      }),
    ],
  })

  it('shows the phone that saw nothing at zero, without changing the count', async () => {
    api = fakeApi({ '/api/sessions/1042': loadOfSix, '/api/cameras': attachedCams })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')

    // The headline is still 6 — a camera that counted nothing adds nothing.
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('6')

    const stats = [...view.container.querySelectorAll('.stat')].map((n) => n.textContent || '')
    expect(stats.some((t) => t.includes('Main gate — loading side') && t.includes('6'))).toBe(true)
    // The phone is listed, at 0, rather than dropped off the load it was on.
    expect(stats.some((t) => t.includes('Mobile — phone') && t.includes('0'))).toBe(true)

    // Two cameras now, so the per-camera build-up renders and names why the phone is empty,
    // rather than reading as "the phone was not on this load".
    expect(await screen.findByText('How each camera counted')).toBeInTheDocument()
    expect(screen.getByText('counted nothing on this load')).toBeInTheDocument()

    // And the Details row names both cameras, not just the one that scored.
    expect(screen.getByText('Cameras').nextElementSibling?.textContent).toContain('Mobile — phone')

    // Only ONE camera actually counted, so this is not a cross-checked load: the sacks-a-minute
    // rate — a real pace of that camera's count — stays shown. It is hidden only when two
    // cameras counted and the figure is reconciled across them.
    expect(screen.getByText('Sacks a minute')).toBeInTheDocument()

    // Retargeted 2026-08-31, same reason as above: the "both cameras agree on" clause was
    // removed, so its absence is not a fact about this load. With the phone at zero every
    // counted sack is solo, so the key must be there — and it must not claim an agreement.
    expect(view.container.textContent).toContain('Highlighted bars include sacks only one camera saw.')
    expect(view.container.textContent).not.toContain('agree')
  })

  it('invents no camera onto a load that has no per-camera evidence at all', async () => {
    // A load counted before per-camera tallies existed comes back with `per_camera: []` and a
    // real headline. Its cameras are unknown, not zero — so NONE is injected, and the page must
    // not print "counted nothing" against a camera beside a count of 412.
    api = fakeApi({
      '/api/sessions/1042': detail({
        area_id: 1,
        net_count: 412,
        loaded_count: 412,
        per_camera: [],
        events: [1, 2, 3].map((i) => event(i, at(`06:1${i}`))),
      }),
      '/api/cameras': attachedCams,
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('412')
    // No camera is named at 0, and the per-camera panel does not appear.
    expect(view.container.textContent).not.toContain('Mobile — phone')
    expect(view.container.textContent).not.toContain('counted nothing on this load')
    expect(screen.queryByText('How each camera counted')).not.toBeInTheDocument()
  })

  it('does not invent a phone onto a load at a DIFFERENT point', async () => {
    // The phone is at point 1; this load is at point 2. It must not appear on it.
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...loadOfSix,
        area_id: 2,
        per_camera: [tally({ camera_id: 9, camera_name: 'Rear yard', net_count: 6, is_highest: true })],
      }),
      '/api/cameras': attachedCams,
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(view.container.textContent).not.toContain('Mobile — phone')
  })

  it('leaves a load nobody watched with two cameras alone — one camera stays one camera', async () => {
    // Only camera 1 is at this point; a single-camera load must still read as single-camera,
    // so the sacks-a-minute rate the single view carries is not hidden by a phantom second row.
    api = fakeApi({
      '/api/sessions/1042': loadOfSix,
      '/api/cameras': [attachedCams[0]],
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(screen.getByText('Sacks a minute')).toBeInTheDocument()
    expect(screen.queryByText('How each camera counted')).not.toBeInTheDocument()
  })
})

describe('put on and taken off, on a load two cameras counted', () => {
  /** Camera A saw 42 on and 2 off (net 40); camera B saw 37 on, 0 off. Session: 79 on, 2 off. */
  const twoCameras = (over: Partial<SessionDetail> = {}) =>
    detail({
      loaded_count: 79,
      removed_count: 2,
      net_count: 77,
      per_camera: [
        tally({
          camera_id: 1,
          camera_name: 'Main gate — loading side',
          net_count: 40,
          loaded_count: 42,
          removed_count: 2,
          is_highest: true,
        }),
        tally({
          camera_id: 2,
          camera_name: 'Main gate — wide',
          net_count: 37,
          loaded_count: 37,
          removed_count: 0,
          is_highest: false,
        }),
      ],
      consolidated: { count: 40, gap: 3, agree: false, note: '3 apart.' },
      events: [event(1, at('06:13'))],
      ...over,
    })

  it("states the winning camera's own figures, not the sum of both cameras", async () => {
    api = fakeApi({ '/api/sessions/1042': twoCameras() })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')

    // 42 on, 2 off, net 40 — the camera that counted highest, and the pair reconciles with the
    // headline above it.
    expect(screen.getByText('42 put on, 2 taken off again')).toBeInTheDocument()
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('40')
    // The session pair (79 / 2) and the session net (77) are not facts about this truck.
    expect(view.container.textContent).not.toContain('79 put on')
    expect(view.container.textContent).not.toContain('77')
  })

  it('carries the same pair into the Details rows, so the card cannot contradict itself', async () => {
    api = fakeApi({ '/api/sessions/1042': twoCameras() })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Details')
    expect(screen.getByText('Sacks put on').nextElementSibling).toHaveTextContent('42')
    expect(screen.getByText('Sacks taken off').nextElementSibling).toHaveTextContent('2')
    // 42 − 2 = 40 = Counted = Final count. The rows add up.
    expect(screen.getByText('Counted').nextElementSibling).toHaveTextContent('40')
    expect(screen.getByText('Final count').nextElementSibling).toHaveTextContent('40')
  })

  it("does not mistake this camera's removals for the session's, or for zero", async () => {
    // Camera A really did see 2 come off. A screen reading the session column would say 2 here
    // by coincidence, so the low camera's 0 is what separates the two: it is on the same load,
    // and it is not what the winning camera saw.
    api = fakeApi({
      '/api/sessions/1042': twoCameras({
        removed_count: 9,
        loaded_count: 86,
        net_count: 77,
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    // Session says 9 off; this camera saw 2. Neither a session total nor a hardcoded 0.
    expect(screen.getByText('42 put on, 2 taken off again')).toBeInTheDocument()
    expect(screen.getByText('Sacks taken off').nextElementSibling).toHaveTextContent('2')
    expect(screen.getByText('Sacks taken off').nextElementSibling).not.toHaveTextContent('9')
  })

  /**
   * The two surfaces that ENUMERATE the log rather than reading a total.
   *
   * Every assertion above reads an aggregate the server resolved. These two walk
   * `events` themselves, and both cameras commit into that one log — so a realistic
   * event log is what makes the difference visible. The fixtures above carry a single
   * event, which is why both surfaces stated 79 next to a headline of 40 for a build
   * and no test noticed: with one event in the log, right and wrong were the same number.
   *
   * 42 (the winning camera's own `put on`) and 79 (every camera's LOAD rows) are
   * different numbers, so these cannot pass by coincidence.
   */
  const realLog = () =>
    twoCameras({
      // Camera 1 is the winning one: 42 on, 2 off. Camera 2 saw 37 on. 81 rows, 79 of them LOAD.
      events: [
        ...Array.from({ length: 42 }, (_, i) => ({ ...event(i + 1, at('06:13')), camera_id: 1 })),
        ...Array.from({ length: 2 }, (_, i) => ({
          ...event(100 + i, at('06:20'), 'REMOVE' as const),
          camera_id: 1,
        })),
        ...Array.from({ length: 37 }, (_, i) => ({ ...event(200 + i, at('06:25')), camera_id: 2 })),
      ],
      started_at: at('06:12'),
      ended_at: at('06:37'),
    })

  it("draws the pace chart from the winning camera's events, so it sums to what was put on", async () => {
    api = fakeApi({ '/api/sessions/1042': realLog() })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    const chart = (await screen.findByText('How the count built up')).closest(
      '.card-body',
    ) as HTMLElement
    const printed = [...chart.querySelectorAll('.bar-n')].map((n) => Number(n.textContent))
    // 42 — the figure printed as "put on" two rows above it. NOT 79, which is what both
    // cameras' LOAD rows come to and is not a number about this truck.
    expect(printed.reduce((total, n) => total + n, 0)).toBe(42)
    expect(printed.reduce((total, n) => total + n, 0)).not.toBe(79)
    expect(screen.getByText('42 put on, 2 taken off again')).toBeInTheDocument()
  })

  it('leaves a one-camera load on the session figures, which are its own', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({
        loaded_count: 415,
        removed_count: 3,
        net_count: 412,
        events: [event(1, at('06:13'))],
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    // Nothing changed for the ordinary case: with one camera the session columns describe the
    // truck, and they are what is shown.
    expect(screen.getByText('415 put on, 3 taken off again')).toBeInTheDocument()
    expect(screen.getByText('Counted').nextElementSibling).toHaveTextContent('412')
  })

  it('keeps the pair reconciling when the two cameras tie', async () => {
    // Both are `is_highest`, and they disagree about HOW the truck got to 40: 40−0 and 42−2.
    // Either is a real observation and either adds up; what must not happen is an average, or a
    // pair that contradicts the headline.
    api = fakeApi({
      '/api/sessions/1042': detail({
        loaded_count: 82,
        removed_count: 2,
        net_count: 80,
        per_camera: [
          tally({ camera_id: 1, camera_name: 'A', net_count: 40, loaded_count: 40, removed_count: 0, is_highest: true }),
          tally({ camera_id: 2, camera_name: 'B', net_count: 40, loaded_count: 42, removed_count: 2, is_highest: true }),
        ],
        consolidated: { count: 40, gap: 0, agree: true, note: 'Both cameras counted 40 — they agree.' },
        events: [event(1, at('06:13'))],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    const note = view.container.querySelector('.stat-note') as HTMLElement
    const [on, off] = [/(\d+) put on/, /(\d+) taken off/].map(
      (re) => Number((note.textContent ?? '').match(re)?.[1]),
    )
    expect(on - off).toBe(40)
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('40')
  })
})

describe('a load whose count does not cover everything', () => {
  /** One camera, three events — the ordinary load these facts are added to. */
  const single = detail({
    events: [event(1, at('06:13')), event(2, at('06:20')), event(3, at('06:45'), 'REMOVE')],
  })

  it('says on the load’s page that footage is missing', async () => {
    api = fakeApi({ '/api/sessions/1042': detail({ ...single, has_unverified_gap: true }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(
      await screen.findByText('Some footage from this load is missing.'),
    ).toBeInTheDocument()
    // The figure stays exactly as it was: this says what is missing, not that the count is wrong.
    expect(document.querySelector('.stat-value')).toHaveTextContent('412')
    expect(screen.getByText('415 put on, 3 taken off again')).toBeInTheDocument()
  })

  it('says the truck arrived with sacks already on it', async () => {
    api = fakeApi({ '/api/sessions/1042': detail({ ...single, preexisting_sacks: true }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(
      await screen.findByText(
        'This truck already had sacks on it when the load started, so they are not in this count.',
      ),
    ).toBeInTheDocument()
  })

  it('says both when both are true, and neither when neither is', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({ ...single, has_unverified_gap: true, preexisting_sacks: true }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Some footage from this load is missing.')
    expect(screen.getByText(/already had sacks on it/)).toBeInTheDocument()
    // Neutral: no alarm colour, no banner, no exclamation, no "warning".
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const alarm of ['warning', 'error', 'invalid', 'unreliable', 'incomplete', '!'])
      expect(words).not.toContain(alarm)
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
  })

  it('marks the row in the table, so a clean load does not look the same', async () => {
    api = fakeApi({
      '/api/sessions': sessionsRoute([], [
        load({ id: 1042, has_unverified_gap: true }),
        load({ id: 1041, preexisting_sacks: true }),
        load({ id: 1040 }),
      ]),
    })
    const { view } = mount(<Loads />)
    await screen.findByText('L-1042')
    const rows = view.container.querySelectorAll('tbody tr')
    expect(within(rows[0] as HTMLElement).getByText('some footage missing')).toBeInTheDocument()
    // "arrived with sacks" was removed from the table at the owner's request: a load that
    // arrived already loaded is no longer marked on the row (it is still recorded and still
    // explained on the load's own page).
    expect(within(rows[1] as HTMLElement).queryByText('arrived with sacks')).toBeNull()
    // The clean one carries neither.
    expect(within(rows[2] as HTMLElement).queryByText('some footage missing')).toBeNull()
    expect(within(rows[2] as HTMLElement).queryByText('arrived with sacks')).toBeNull()
    // Neutral grey, like every other statement of fact on a row.
    expect(within(rows[0] as HTMLElement).getByText('some footage missing')).toHaveClass('pill--off')
  })

  it('says nothing about coverage on an ordinary load', async () => {
    api = fakeApi({ '/api/sessions/1042': single })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    const words = view.container.textContent ?? ''
    expect(words).not.toContain('footage')
    expect(words).not.toContain('already had sacks')
  })
})

/**
 * A count of nothing, and whether it could have been anything else.
 *
 * The product owner's own mill video reported 0 with a green tick and no word about why:
 * sacks in the picture on 99.7% of the frames looked at, and no truck bed marked out for the
 * camera to count them onto, so nothing could ever have been counted. The server decides
 * which kind of zero a load is and writes the sentence; this screen is where a person reads
 * it. A note nobody sees is not a report, which is why these tests are on the rendered page
 * and on the file it downloads rather than on the payload.
 */
describe('a count that could not be attempted', () => {
  /** The server's own words, copied from `app/services/counting_region.py`. Copied and not
   *  generated: the point of showing it verbatim is that nothing on the way to the screen
   *  rewords it, and a test that built the string the same way the page does could not
   *  tell. */
  const NO_BED =
    'No sacks were counted on this video: the truck bed has not been marked out for this ' +
    'camera, and no whole truck was ever in shot for the system to work it out on its own, ' +
    'so there was nowhere for a sack to be counted onto. Sacks were in the picture on ' +
    '1,770 of the 1,775 frames looked at, so this count of nothing is about the truck ' +
    "bed and not about the video. Mark out the truck bed on this camera's picture and put " +
    'the file through again.'

  /** An upload that finished, counted nothing, and knows why. */
  const unexplained = (over: Partial<SessionDetail> = {}) =>
    detail({
      id: 1042,
      type: 'UPLOAD',
      loaded_count: 0,
      removed_count: 0,
      net_count: 0,
      notes: [
        { kind: 'UPLOAD_SOURCE', message: 'Uploaded video analysis of mill.mp4', at: at('06:12') },
        { kind: 'NO_TRUCK_BED', message: NO_BED, at: at('06:13') },
      ],
      ...over,
    })

  it('says why the count is nothing, in the server’s own words', async () => {
    api = fakeApi({ '/api/sessions/1042': unexplained() })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(NO_BED)).toBeInTheDocument()
    // The figure is not softened, hidden or guessed at: it stays the zero it was.
    expect(document.querySelector('.stat-value')).toHaveTextContent('0')
  })

  it('leaves a genuine zero as a bare zero', async () => {
    // The same load with the same count and no note — which is what the server sends when a
    // bed WAS marked out and nothing crossed it. A page that explained every zero would be
    // as much use as one that explained none.
    api = fakeApi({ '/api/sessions/1042': unexplained({ notes: [] }) })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(document.querySelector('.stat-value')).toHaveTextContent('0')
    expect(view.container.textContent).not.toContain('truck bed')
  })

  it('says it neutrally, like every other fact about what was watched', async () => {
    api = fakeApi({ '/api/sessions/1042': unexplained() })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText(NO_BED)
    expect(screen.getByText(NO_BED)).toHaveClass('stat-note')
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const alarm of ['warning', 'error', 'invalid', 'unreliable', '!'])
      expect(words).not.toContain(alarm)
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
  })

  it('still has no "what happened" timeline — the other notes stay off the page', async () => {
    api = fakeApi({
      '/api/sessions/1042': unexplained({
        notes: [
          { kind: 'UPLOAD_SOURCE', message: 'Uploaded video analysis of mill.mp4', at: at('06:12') },
          { kind: 'NO_TRUCK_BED', message: NO_BED, at: at('06:13') },
          { kind: 'GHOST_EXIT', message: 'ghost exit on track 7 at 42.1s into the video' },
        ],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText(NO_BED)
    // What changes how to read the number is on the page; the record's own bookkeeping is not.
    expect(view.container.textContent).not.toContain('ghost exit on track 7')
    expect(view.container.textContent).not.toContain('Uploaded video analysis')
  })

  /**
   * SAC-76. The server's own words again, copied from `app/services/counting_region.py`.
   *
   * The third kind of unattemptable count, and the one that says two things the operator
   * drew do not meet rather than naming one they did not draw. It reaches this page for the
   * same reason the first one does: without it the zero above reads as an answer, and this
   * one has the system's own coverage check agreeing there is nothing to explain.
   */
  const BED_NOT_WATCHED =
    'No sacks were counted on this video: every sack seen was outside the part of the ' +
    'picture this camera watches, so none of them could be counted onto the truck bed ' +
    'marked out for this camera. Sacks were in the picture and outside the watched part ' +
    'on 1,770 of the 1,775 frames looked at, so this count of nothing is about the two ' +
    'shapes marked out on this camera and not about the video. Check that the part of the ' +
    'picture being watched takes in the whole truck bed, and put the file through again.'

  it('says why a zero over an unwatched truck bed is not an answer', async () => {
    api = fakeApi({
      '/api/sessions/1042': unexplained({
        notes: [{ kind: 'TRUCK_BED_NOT_WATCHED', message: BED_NOT_WATCHED, at: at('06:13') }],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(BED_NOT_WATCHED)).toBeInTheDocument()
    // Same voice as the other two: a fact about what was watched, no red and no alarm.
    expect(screen.getByText(BED_NOT_WATCHED)).toHaveClass('stat-note')
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
    // And the figure is left as the zero it was.
    expect(document.querySelector('.stat-value')).toHaveTextContent('0')
  })

  /**
   * SAC-78. The server's own words again, copied from `app/services/counting_region.py`.
   *
   * The fourth kind, and the only one that replaced a sentence rather than a silence: this
   * page used to render `NO_TRUCK_BED` here, telling the operator no truck had been in shot
   * about footage in which one was detected and thrown away by the shape they drew.
   */
  const TRUCK_SHUT_OUT =
    'No sacks were counted on this video: a truck was in shot but outside the part of ' +
    'the picture this camera watches, so the system could not work out where its truck ' +
    'bed was and there was nowhere for a sack to be counted onto. A truck was in the ' +
    'picture and outside the watched part on 1,743 of the 1,775 frames looked at, so ' +
    'this count of nothing is about the part of the picture this camera watches and not ' +
    'about the video. Check that the part of the picture being watched takes in the ' +
    'whole truck, and put the file through again.'

  it('says why a zero from a truck outside the watched part is not an answer', async () => {
    api = fakeApi({
      '/api/sessions/1042': unexplained({
        notes: [{ kind: 'TRUCK_OUTSIDE_WATCHED_PART', message: TRUCK_SHUT_OUT, at: at('06:13') }],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(TRUCK_SHUT_OUT)).toBeInTheDocument()
    // Same voice as the other three: a fact about what was watched, no red and no alarm.
    expect(screen.getByText(TRUCK_SHUT_OUT)).toHaveClass('stat-note')
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
    // The figure is left as the zero it was, and the page does not also claim no truck
    // was there — which is the sentence this kind exists to replace.
    expect(document.querySelector('.stat-value')).toHaveTextContent('0')
    expect(view.container.textContent).not.toContain('no whole truck was ever in shot')
  })

  it('reports a partial count too, which is the same fault with a number on it', async () => {
    const partial =
      'The truck was only in shot for part of this video — 412 of the 1,775 frames looked ' +
      'at — so this is a count of that part and not of the whole file.'
    api = fakeApi({
      '/api/sessions/1042': unexplained({
        loaded_count: 2,
        net_count: 2,
        notes: [{ kind: 'TRUCK_SEEN_PART_OF_THE_TIME', message: partial, at: at('06:13') }],
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(partial)).toBeInTheDocument()
    expect(document.querySelector('.stat-value')).toHaveTextContent('2')
  })
})

describe('a count with a flagged event in it — SAC-79', () => {
  /**
   * The server's own sentence, from `app/services/upload_alerts.py`.
   *
   * A different kind of fact from the four above: not "this count could not be attempted"
   * but "this count has a named event in it worth checking". Clip 1 of the owner's own
   * footage books a phantom −1 at 42.8s for a sack that never left the bed, reports net 8
   * against 9 real carries, and used to carry nothing at all saying so — because the
   * upload path computed the flag and threw it away.
   */
  const FLAGGED =
    '2 counts in this analysis were flagged as doubtful: a sack going onto the truck ' +
    'could not be judged with confidence on track 5 at 35.3s into the video; a sack ' +
    'coming off the truck could not be judged with confidence on track 12 at 42.8s into ' +
    'the video. There is no video to watch back for these: an uploaded file is analysed ' +
    'without anything recording it.'

  /** The same upload as above, but the FSM flagged two of the crossings it counted. */
  const flagged = (over: Partial<SessionDetail> = {}) =>
    detail({
      id: 1042,
      type: 'UPLOAD',
      loaded_count: 9,
      removed_count: 1,
      net_count: 8,
      alert_count: 2,
      unreviewed_alert_count: 2,
      notes: [
        { kind: 'UPLOAD_SOURCE', message: 'Uploaded video analysis of mill.mp4', at: at('06:12') },
        { kind: 'COUNTS_FLAGGED_AS_DOUBTFUL', message: FLAGGED, at: at('06:14') },
      ],
      ...over,
    })

  it('shows which counts the system flagged, and that there is nothing to watch back', async () => {
    api = fakeApi({ '/api/sessions/1042': flagged() })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(FLAGGED)).toBeInTheDocument()
    // The figure is not softened or hidden: the count stays the count, and the flag sits
    // beside it. Same furniture and same voice as every other fact about what was watched.
    expect(document.querySelector('.stat-value')).toHaveTextContent('8')
    expect(screen.getByText(FLAGGED)).toHaveClass('stat-note')
  })

  it('leaves an unflagged count completely unmarked', async () => {
    // The same load with the same number and no flag note — which is what the server sends
    // for an upload the FSM was confident about all the way through. A page that marked
    // every load would be as much use as one that marked none, which is where this started.
    api = fakeApi({
      '/api/sessions/1042': flagged({
        alert_count: 0,
        unreviewed_alert_count: 0,
        notes: [
          {
            kind: 'UPLOAD_SOURCE',
            message: 'Uploaded video analysis of mill.mp4',
            at: at('06:12'),
          },
        ],
      }),
    })
    const { view } = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    expect(document.querySelector('.stat-value')).toHaveTextContent('8')
    expect(view.container.textContent).not.toContain('flagged as doubtful')
    expect(view.container.textContent).not.toContain('no video to watch back')
  })

  it('keeps the coverage sentence and the flag sentence as two separate facts', async () => {
    // Both on one load: the count could not be attempted AND an event inside it is
    // doubtful. Rendered as two sentences, because collapsing them into one voice is what
    // SAC-75 and SAC-76 were about — and one list holding both kinds is how that happens.
    const partial =
      'The truck was only in shot for part of this video — 412 of the 1,775 frames looked ' +
      'at — so this is a count of that part and not of the whole file.'
    api = fakeApi({
      '/api/sessions/1042': flagged({
        notes: [
          { kind: 'TRUCK_SEEN_PART_OF_THE_TIME', message: partial, at: at('06:13') },
          { kind: 'COUNTS_FLAGGED_AS_DOUBTFUL', message: FLAGGED, at: at('06:14') },
        ],
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText(partial)).toBeInTheDocument()
    expect(screen.getByText(FLAGGED)).toBeInTheDocument()
    // The one that can mean the figure was never a measurement is read first.
    const text = document.body.textContent ?? ''
    expect(text.indexOf(partial)).toBeLessThan(text.indexOf(FLAGGED))
  })
})

describe('a load that cannot be read', () => {
  it('quotes the server and keeps a way back', async () => {
    api = fakeApi({ '/api/sessions/1042': new Refuse(500, 'the query timed out') })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(
      await screen.findByText('That load could not be read: the query timed out'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '← All loads' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('re-reads when asked', async () => {
    let broken = true
    api = fakeApi({
      '/api/sessions/1042': () => (broken ? new Refuse(503, 'restarting') : detail()),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('That load could not be read: restarting')
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Sacks loaded on this truck')).toBeInTheDocument()
  })

  it('says it is reading while the request hangs', async () => {
    api = fakeApi({ '/api/sessions/1042': new Hang() })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    expect(await screen.findByText('Reading the load…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })
})

describe('how the count built up', () => {
  it('buckets the real count events, and prints each bar’s figure', async () => {
    const events = Array.from({ length: 24 }, (_, i) =>
      event(i + 1, at(`06:${String(13 + i).padStart(2, '0')}`)),
    )
    api = fakeApi({
      '/api/sessions/1042': detail({
        events,
        loaded_count: 24,
        removed_count: 0,
        net_count: 24,
        started_at: at('06:12'),
        ended_at: at('06:37'),
        duration_s: 25 * 60,
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    // Inside the card the figures are in, ruled off from them — not a card of its own.
    const chart = screen.getByText('How the count built up').closest('.card-body') as HTMLElement
    expect(chart.querySelector('.stat-label')).toBeInTheDocument()
    const printed = [...chart.querySelectorAll('.bar-n')].map((n) => n.textContent)
    expect(printed).toHaveLength(12)
    // The bars are the load's own events, so they sum to what was put on.
    expect(printed.reduce((total, n) => total + Number(n), 0)).toBe(24)
    // The legend is the two times, nothing else.
    const legend = chart.querySelector('.legend') as HTMLElement
    expect(legend).toHaveTextContent('06:12')
    expect(legend).toHaveTextContent('06:37')
    expect(legend.textContent).not.toContain('each bar')
  })

  /**
   * The states with no bars to draw, one test each.
   *
   * Suppressing the whole block was the previous behaviour, on the reasoning that a shape
   * drawn from nothing looks like an answer. That half stands. But it collapsed the left
   * card to 191px against a 386px Details card beside it — a 196px hole between two
   * side-by-side cards, which is the exact fault the product owner rejected once already
   * in this exact place, reintroduced by the fix for it. So the block stays and says which
   * state it is in.
   *
   * Every fixture below is built so that the WRONG answer is one of the OTHER sentences
   * rather than nothing at all: each test names the sentence its state must produce and
   * denies the neighbours it must not. A bare "no bars were drawn" assertion would pass in
   * all of them and prove none of them.
   */
  it('draws no bars when no per-sack times came with the count, and says so', async () => {
    // 412 counted, no rows: the total stands and only its breakdown is absent. Nothing here
    // may cast doubt on the 412, and nothing may blame a cause — retention deletes media
    // assets and never count events, so "the times were not kept" named a cause this build
    // cannot produce.
    api = fakeApi({ '/api/sessions/1042': detail({ events: [] }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('Sacks loaded on this truck')
    // The heading stays, so the card keeps its height and the columns still end level.
    const chart = (await screen.findByText('How the count built up')).closest(
      '.card-body',
    ) as HTMLElement
    // Nothing is drawn. This is the half of the old behaviour that was right.
    expect(chart.querySelectorAll('.bar-n')).toHaveLength(0)
    expect(chart.querySelector('.spark')).toBeNull()
    expect(
      screen.getByText(
        'No per-sack times are available for this count, so only the total can be shown.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/counted nothing/)).toBeNull()
    expect(screen.queryByText(/not counted anything yet/)).toBeNull()
  })

  /**
   * A load the cameras counted, corrected to zero — two sentences on one card.
   *
   * `corrected_net` is validated `ge=0` in `schemas/api.py`, so zero is a legal correction.
   * The note under the figure reads "Counted 40 · corrected to 0 by …", and three lines
   * below it this block used to read "Nothing was counted in this load", because it asked
   * `loadCount`, which is the corrected figure. The cameras counted 40; what this branch
   * asks about is the cameras.
   */
  it('does not say the cameras counted nothing on a load corrected to zero', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({
        events: [],
        loaded_count: 40,
        removed_count: 0,
        net_count: 40,
        corrected_net: 0,
        corrections: [
          {
            id: 1,
            original_net: 40,
            corrected_net: 0,
            reason: 'Wrong truck — nothing left the mill on this one',
            evidence_ref: null,
            actor: 'supervisor',
            created_at: at('07:00'),
          },
        ],
      }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    // The statement this block has to agree with, on the same card, three lines up.
    const note = document.querySelector('.stat-note') as HTMLElement
    expect(note.textContent).toContain('Counted 40')
    expect(note.textContent).toContain('corrected to 0')
    expect(
      screen.getByText(
        'No per-sack times are available for this count, so only the total can be shown.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/counted nothing/)).toBeNull()
  })

  /**
   * A load whose rows are all REMOVE still has per-sack times, and the card must not claim
   * they were lost.
   *
   * `paceBars` keeps only LOAD rows, so such a load has no bars — and the old sentence blamed
   * retention for an emptiness the filter caused, on a payload that still had its times.
   * Whatever this card says about the times, it cannot say they were not kept.
   */
  it('does not claim the times are gone when the rows are all removals', async () => {
    const payload = detail({
      loaded_count: 7,
      removed_count: 2,
      net_count: 5,
      events: [event(1, at('06:13'), 'REMOVE'), event(2, at('06:14'), 'REMOVE')],
    })
    api = fakeApi({ '/api/sessions/1042': payload })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    expect(
      screen.getByText(
        'No per-sack times are available for this count, so only the total can be shown.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByText(/were not kept/)).toBeNull()
    expect(screen.queryByText(/counted nothing/)).toBeNull()
  })

  it('says the cameras counted nothing rather than blaming missing times', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({ events: [], net_count: 0, loaded_count: 0, removed_count: 0 }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    expect(
      screen.getByText('The cameras counted nothing in this load, so there is no build-up to show.'),
    ).toBeInTheDocument()
    // The neighbours must not also appear — the states are mutually exclusive.
    expect(screen.queryByText(/per-sack times/)).toBeNull()
    expect(screen.queryByText(/no start time stored/)).toBeNull()
    expect(screen.queryByText(/not counted anything yet/)).toBeNull()
  })

  it('says nothing has been counted YET while the load is still counting', () => {
    // On the function rather than the screen: this page's head pill is hard-coded
    // "Finished", so rendering an open load would put a defect of its own inside the
    // assertion. The tense is this function's decision and nothing else's.
    const open = { status: 'ACTIVE' as const, ended_at: null, duration_s: null, finalized_at: null }
    const nothingCounted = { events: [], net_count: 0, loaded_count: 0, removed_count: 0 }
    expect(paceAbsence(detail({ ...nothingCounted, ...open }))).toBe(
      'The cameras have not counted anything yet, so there is no build-up to show.',
    )
    // An upload part-way through its analysis is not a load that counted nothing either —
    // its events are still landing.
    expect(paceAbsence(detail({ ...nothingCounted, ...open, status: 'PROCESSING' }))).toBe(
      'The cameras have not counted anything yet, so there is no build-up to show.',
    )
    // The same emptiness on a finished load, which is the sentence the tense is measured
    // against: nothing but the status differs between these fixtures.
    expect(paceAbsence(detail(nothingCounted))).toBe(
      'The cameras counted nothing in this load, so there is no build-up to show.',
    )
  })

  it('still says the cameras counted nothing when a correction raised the figure', () => {
    // Finding 3 the other way round: cameras 0, corrected to 40. `loadCount` is 40, so
    // asking for BOTH figures to be zero would answer this state with the per-sack-times
    // sentence — missing times for a count no camera ever made. The sentence says "the
    // cameras", which stays true under a headline of 40.
    expect(
      paceAbsence(
        detail({ events: [], net_count: 0, loaded_count: 0, removed_count: 0, corrected_net: 40 }),
      ),
    ).toBe('The cameras counted nothing in this load, so there is no build-up to show.')
  })

  it('gives the same answer however the bars went missing', () => {
    // A cross-checked load whose winning camera has rows, none of them put-on: `events` is
    // not empty and there is still nothing to plot. `paceAbsence` reads `paceBars`, never
    // the log, so how many rows came back is not a question it asks — and this is the same
    // state as a load with no rows at all.
    expect(
      paceAbsence(
        detail({
          consolidated: { count: 40, gap: 3, agree: false, note: 'One camera saw 3 fewer.' },
          per_camera: [
            tally({ camera_id: 2, camera_name: 'Godown side', net_count: 40, is_highest: true }),
            tally({ camera_id: 1, net_count: 37 }),
          ],
          events: [{ ...event(1, at('06:13'), 'REMOVE'), camera_id: 2 }],
        }),
      ),
    ).toBe('No per-sack times are available for this count, so only the total can be shown.')
  })

  it('reports a load with no start time as the record fault it is', () => {
    // Asserted on the function rather than the screen: `started_at` is non-null in the
    // rendered type, and the guard exists for rows that predate it. A screen test would
    // have to lie about the type to reach this branch.
    //
    // The fixture counted 412 with no rows, so every other state here answers with a
    // different sentence.
    expect(paceAbsence(detail({ events: [], started_at: null as unknown as string }))).toBe(
      'This load has no start time stored, so the build-up cannot be shown.',
    )
    // No start time AND nothing counted is the one fixture where the ORDER of the branches
    // is the answer rather than the words: both sentences are true of it, and the one that
    // reports a fault in the load's own record wins over the one that says the load is fine.
    // Without this line the two branches can be swapped and the suite stays green.
    expect(
      paceAbsence(
        detail({
          events: [],
          net_count: 0,
          loaded_count: 0,
          removed_count: 0,
          started_at: null as unknown as string,
        }),
      ),
    ).toBe('This load has no start time stored, so the build-up cannot be shown.')
  })

  it('says nothing when there is a chart to draw', () => {
    // The negative case, so a reason cannot leak onto a load that has one. The fixture's
    // default carries no events, which is why this passes its own.
    expect(paceAbsence(detail({ events: [event(1, at('06:13'))] }))).toBeNull()
  })

  /**
   * The legend row lives OUTSIDE the chart branch, and this is what says so.
   *
   * The comment beside it in `LoadDetail.tsx` calls moving it back inside "how this fault
   * returns" — and it was moved back, by a reviewer, against a green suite: 216 of 216
   * passed with the row in the wrong place. The two times are the load's own start and
   * finish, true whether or not there are per-sack times between them, and keeping the row
   * in both branches is what makes the block one height.
   */
  it('keeps the two times under the block when there is no chart', async () => {
    api = fakeApi({ '/api/sessions/1042': detail({ events: [] }) })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    const chart = (await screen.findByText('How the count built up')).closest(
      '.card-body',
    ) as HTMLElement
    // The state: a sentence where the chart would be, and no chart. Which sentence is the
    // business of the tests above; this one fails only if the row moves.
    expect(chart.querySelector('.spark')).toBeNull()
    expect(chart.querySelector('.sub')?.textContent).toBeTruthy()
    const legend = chart.querySelector('.legend')
    expect(legend).not.toBeNull()
    expect(legend as HTMLElement).toHaveTextContent('06:12')
    expect(legend as HTMLElement).toHaveTextContent('06:50')
  })

  /**
   * Both boxes are declared at the same height, from one constant.
   *
   * What this does NOT cover: that either box renders at that height, or that the two
   * columns end level. jsdom does no layout — `offsetHeight` is 0 for both — so the
   * levelness the comments in `LoadDetail.tsx` are about was measured in a browser and
   * cannot be measured here. What is covered is the part that rots quietly: the placeholder
   * carried a hand-copied `104px`, equal to `.spark{height:104px}` in `index.css` by nothing
   * but coincidence, and a change to either number would have shown up as a step between
   * two cards long before it showed up in a test.
   */
  it('gives the placeholder the chart’s own declared height', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({
        events: [event(1, at('06:13')), event(2, at('06:20'))],
        loaded_count: 2,
        removed_count: 0,
        net_count: 2,
      }),
    })
    const withChart = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    const spark = withChart.view.container.querySelector('.spark') as HTMLElement
    expect(spark.style.height).toBe(`${PACE_CHART_HEIGHT}px`)
    withChart.view.unmount()

    api = fakeApi({ '/api/sessions/1042': detail({ events: [] }) })
    const noChart = mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    const placeholder = noChart.view.container.querySelector('.sub')?.parentElement as HTMLElement
    expect(placeholder.style.height).toBe(spark.style.height)
  })

  it('puts every event in a bucket, first and last included', () => {
    const slices = paceBars(
      detail({
        started_at: at('06:00'),
        ended_at: at('06:12'),
        events: [event(1, at('06:00')), event(2, at('06:06')), event(3, at('06:12'))],
      }),
    )
    expect(slices).toHaveLength(12)
    expect(slices.reduce((a, b) => a + b, 0)).toBe(3)
    expect(slices[0]).toBe(1)
    expect(slices[11]).toBe(1)
  })
})
