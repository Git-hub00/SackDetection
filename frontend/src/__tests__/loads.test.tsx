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
import { LoadDetail, paceAbsence, paceBars } from '../pages/LoadDetail'
import { Loads } from '../pages/Loads'
import { countSheet } from '../countSheet'
import {
  area,
  at,
  detail,
  fakeApi,
  Hang,
  load,
  mount,
  page,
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

describe('the loads table', () => {
  /**
   * The columns, asserted as a list, so a change to them is a decision and not a drift.
   *
   * People was removed at the product owner's request after they looked at the real table:
   * on their data it read 0 in every row, and it was occupying a column of a table meant to
   * be read across a room. The figure is not deleted — `human_count` is still counted,
   * still stored, and still on the load's own page as "People seen".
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
    // Six, not seven: the trailing unlabelled column carries the Finished/Counting pill.
    expect(headers).toEqual(['Load', 'Loading point', 'When', 'How long', 'Sacks', ''])
    // The body must match the head, or the pill lands under the wrong heading.
    const cells = document.querySelectorAll('table.tbl tbody tr:first-child td')
    expect(cells).toHaveLength(headers.length)
  })

  it('lists the loads with the figure a mill would quote', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Godown 2 dock' })],
      '/api/sessions': sessionsRoute([], [
        load({ id: 1042 }),
        load({ id: 1041, area_id: 2, net_count: 568, loaded_count: 568, removed_count: 0, human_count: 8 }),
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
    // The counted figure is not thrown away — it is on the badge for anybody checking.
    expect(within(row).getByTitle('Counted 412, corrected')).toBeInTheDocument()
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
    api = fakeApi({
      '/api/sessions/1042': detail({
        ...single,
        net_count: 404,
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
    await screen.findByText('Counted by 2 cameras')
    // The load's figure is the higher of the two, and the screen says which one that is.
    expect(view.container.querySelector('.stat-value')).toHaveTextContent('409')
    const highest = screen.getByText('Main gate — loading side').closest('.row') as HTMLElement
    expect(within(highest).getByText("the higher count — this is the load's figure")).toBeInTheDocument()
    expect(within(highest).getByText('409')).toBeInTheDocument()
    const lower = screen.getByText('Main gate — wide').closest('.row') as HTMLElement
    expect(within(lower).getByText('lower by 5')).toBeInTheDocument()
    expect(screen.getByText('5 apart')).toBeInTheDocument()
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

  it('quotes the same figures in the count sheet', () => {
    const sheet = countSheet(twoCameras(), 'Main gate')
    expect(sheet).toContain('counted,40')
    expect(sheet).toContain('put on,42')
    expect(sheet).toContain('taken off,2')
    expect(sheet).toContain('final count,40')
    // The sum of both cameras' events is not in the file either.
    expect(sheet).not.toContain('counted,77')
    expect(sheet).not.toContain('put on,79')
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

  it('numbers the count sheet up to what was put on, not up to both cameras combined', () => {
    const sheet = countSheet(realLog(), 'Main gate')
    const putOn = (sheet.match(/,put on$/gm) ?? []).length
    const takenOff = (sheet.match(/,taken off$/gm) ?? []).length
    // A sheet whose header says `put on,42` and then numbers sacks 1 to 79 is a sheet that
    // disagrees with itself, and with the gate register it exists to be checked against.
    expect(putOn).toBe(42)
    expect(takenOff).toBe(2)
    expect(sheet).toContain('put on,42')
    expect(sheet).toContain('\n42,')
    expect(sheet).not.toContain('\n43,')
    expect(sheet).not.toContain('\n79,')
  })

  it('still walks the whole log when one camera counted, where the log IS the truck', () => {
    // The guard against fixing the two-camera case by breaking the ordinary one.
    const sheet = countSheet(
      detail({
        loaded_count: 3,
        removed_count: 1,
        net_count: 2,
        events: [
          event(1, at('06:13')),
          event(2, at('06:14')),
          event(3, at('06:15')),
          event(4, at('06:16'), 'REMOVE'),
        ],
      }),
      'Main gate',
    )
    expect((sheet.match(/,put on$/gm) ?? []).length).toBe(3)
    expect((sheet.match(/,taken off$/gm) ?? []).length).toBe(1)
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
    expect(within(rows[1] as HTMLElement).getByText('arrived with sacks')).toBeInTheDocument()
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
   * No events: no bars, but the block stays and says which of three things happened.
   *
   * Suppressing the whole block was the previous behaviour, on the reasoning that a shape
   * drawn from nothing looks like an answer. That half stands. But it collapsed the left
   * card to 191px against a 386px Details card beside it — a 196px hole between two
   * side-by-side cards, which is the exact fault the product owner rejected once already
   * in this exact place, reintroduced by the fix for it.
   *
   * So these assert three things at once: no invented bars, the heading still there, and
   * the reason named. The reasons are separated because they call for different responses,
   * and a single "no data" would hide which one a reader is looking at.
   */
  it('draws no bars when there are no events, and says why instead', async () => {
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
    // A count that stands, with only its breakdown missing — the wording must not cast
    // doubt on the figure itself, or somebody goes looking for a fault that is not there.
    expect(
      screen.getByText('The per-sack times were not kept for this load, so only the total can be shown.'),
    ).toBeInTheDocument()
  })

  it('says the load counted nothing rather than blaming missing times', async () => {
    api = fakeApi({
      '/api/sessions/1042': detail({ events: [], net_count: 0, loaded_count: 0, removed_count: 0 }),
    })
    mount(<LoadDetail />, { route: '/loads/1042', path: '/loads/:id' })
    await screen.findByText('How the count built up')
    expect(
      screen.getByText('Nothing was counted in this load, so there is no build-up to show.'),
    ).toBeInTheDocument()
    // The other two reasons must not also appear — they are mutually exclusive.
    expect(screen.queryByText(/per-sack times were not kept/)).toBeNull()
    expect(screen.queryByText(/no start time stored/)).toBeNull()
  })

  it('reports a load with no start time as the record fault it is', () => {
    // Asserted on the function rather than the screen: `started_at` is non-null in the
    // rendered type, and the guard exists for rows that predate it. A screen test would
    // have to lie about the type to reach this branch.
    expect(paceAbsence(detail({ events: [], started_at: null as unknown as string }))).toBe(
      'This load has no start time stored, so the build-up cannot be shown.',
    )
  })

  it('says nothing when there is a chart to draw', () => {
    // The negative case, so a reason cannot leak onto a load that has one. The fixture's
    // default carries no events, which is why this passes its own.
    expect(paceAbsence(detail({ events: [event(1, at('06:13'))] }))).toBeNull()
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

describe('the count sheet', () => {
  it('carries the correction and one line per real event', () => {
    const sheet = countSheet(
      detail({
        corrected_net: 414,
        corrections: [
          {
            id: 1,
            original_net: 412,
            corrected_net: 414,
            reason: 'A sack was missed at the start',
            evidence_ref: null,
            actor: 'Sri Lakshmi Rice Mill',
            created_at: at('07:31'),
          },
        ],
        events: [event(1, at('06:13')), event(2, at('06:14')), event(3, at('06:45'), 'REMOVE')],
      }),
      'Main gate',
    )
    expect(sheet).toContain('load,L-1042')
    expect(sheet).toContain('loading point,"Main gate"')
    expect(sheet).toContain('counted,412')
    expect(sheet).toContain('corrected to,414')
    expect(sheet).toContain('corrected by,"Sri Lakshmi Rice Mill at 07:31"')
    expect(sheet).toContain('final count,414')
    expect(sheet).toContain('1,06:13,put on')
    expect(sheet).toContain('2,06:14,put on')
    expect(sheet).toContain('-,06:45,taken off')
  })

  it('carries what the count does not cover', () => {
    const sheet = countSheet(
      detail({ has_unverified_gap: true, preexisting_sacks: true, events: [event(1, at('06:13'))] }),
      'Main gate',
    )
    // In the header, for the same reason the correction is: a sheet somebody checks against a
    // register has to say what it does not cover.
    expect(sheet).toContain('footage,some is missing')
    expect(sheet).toContain('truck on arrival,already had sacks')
  })

  it('says nothing about coverage for a load with nothing to say', () => {
    const sheet = countSheet(detail({ events: [event(1, at('06:13'))] }), 'Main gate')
    expect(sheet).not.toContain('footage')
    expect(sheet).not.toContain('on arrival')
  })

  it('says the per-sack rows were not kept rather than printing invented times', () => {
    const sheet = countSheet(detail({ events: [] }), 'Main gate')
    expect(sheet).toContain('no per-sack rows were kept for this load')
    // The header still states the totals; what is absent is a per-sack line, and no time is
    // invented to fill one in.
    const rows = sheet.slice(sheet.indexOf('sack_number,time,what'))
    expect(rows).not.toContain('put on')
    expect(rows).not.toContain('taken off')
  })
})
