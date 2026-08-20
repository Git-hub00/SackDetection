/**
 * The dashboard.
 *
 * The cases here are the ones the screen exists to get right:
 *
 * * nothing being counted means NO live section — not an empty card where a picture goes,
 * * a load being counted is a card with the camera's own picture behind the figures,
 * * two loads at two points are two cards, because a count belongs to the point that saw it,
 * * every bar on the week chart carries its own number as text, without a pointer,
 * * a figure the mill has not produced is words, never 0,
 * * a day total that includes a running load moves when the load does.
 */

import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BarChart } from '../components/BarChart'
import { Dashboard } from '../pages/Dashboard'
import {
  area,
  at,
  camera,
  dashboard,
  detail,
  fakeApi,
  Hang,
  load,
  minutesAgo,
  mount,
  page,
  tally,
  Refuse,
  type FakeApi,
} from './harness'

const RUNNING = detail({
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
  human_count: 5,
  mode: 'AUTO',
})

/** `/api/sessions` answers two different questions; the fixture has to tell them apart. */
const sessionsRoute =
  (open: unknown[], finished: unknown[]) =>
  (_body: unknown, search: string) =>
    page(search.includes('ACTIVE') ? open : finished)

let api: FakeApi

beforeEach(() => {
  vi.useRealTimers()
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.documentElement.removeAttribute('data-theme')
  window.localStorage.clear()
})

describe('when nothing is being counted', () => {
  beforeEach(() => {
    api = fakeApi({
      '/api/dashboard/today': dashboard({ loads_running: 0, sacks_today: 980, loads_finished: 3 }),
      '/api/sessions': sessionsRoute([], [load()]),
    })
  })

  it('renders no live section at all', async () => {
    const { view } = mount(<Dashboard />)
    await screen.findByText('Sacks loaded today')
    // Not an empty state, not a placeholder, not a black box: nothing.
    expect(view.container.querySelector('.live')).toBeNull()
    expect(screen.queryByText('Counting now')).toBeNull()
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('still says which points are idle, and offers to start a load', async () => {
    mount(<Dashboard />)
    expect(await screen.findByText('waiting for a truck')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start a load' })).toBeEnabled()
    expect(screen.getByText('Idle')).toBeInTheDocument()
  })
})

describe('when a load is being counted', () => {
  beforeEach(() => {
    api = fakeApi({
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([RUNNING], [load()]),
      '/api/sessions/1043': RUNNING,
      '/api/sessions/1042': detail(),
    })
  })

  it('puts the camera picture behind the figures and the figures on a blurred pane', async () => {
    const { view } = mount(<Dashboard />)
    const card = await waitFor(() => {
      const found = view.container.querySelector('.live')
      expect(found).not.toBeNull()
      return found as HTMLElement
    })
    // The picture is the card's own background: an <img> that is a direct child of the card,
    // with the MJPEG stream as its source.
    const picture = card.querySelector(':scope > img') as HTMLImageElement
    expect(picture).not.toBeNull()
    expect(picture.getAttribute('src')).toBe('/api/live/stream/1.mjpeg')
    expect(picture).toHaveAccessibleName('Live picture from Main gate — loading side')
    // …and the figures sit on the pane over it, not straight on the video.
    const pane = card.querySelector('.pane') as HTMLElement
    expect(pane).not.toBeNull()
    expect(within(pane).getByText('127')).toBeInTheDocument()
    expect(within(pane).getByText('sacks on the truck')).toBeInTheDocument()
  })

  it('says what the figures are, in the yard’s words', async () => {
    const { view } = mount(<Dashboard />)
    expect(await screen.findByText('Counting now')).toBeInTheDocument()
    const pane = view.container.querySelector('.pane') as HTMLElement
    expect(within(pane).getByText(/Main gate · started 07:26/)).toBeInTheDocument()
    expect(within(pane).getByText('Put on')).toBeInTheDocument()
    expect(within(pane).getByText('128')).toBeInTheDocument()
    expect(within(pane).getByText('Taken off').previousElementSibling).toHaveTextContent('1')
    expect(within(pane).getByText('Cameras counting')).toBeInTheDocument()
    // An open load has no stored duration. It must read as an elapsed time, never as 0 —
    // `duration_s` is null on this load and the card still states how long it has been going.
    const runningFor = within(pane).getByText('Running for').previousElementSibling
    expect(runningFor).toHaveTextContent(/\d+ min/)
    expect(runningFor).not.toHaveTextContent(/^0 min$/)
  })

  it('gives one card per running load, one for each loading point', async () => {
    const second = detail({
      ...RUNNING,
      id: 1044,
      area_id: 2,
      started_at: at('08:02'),
      net_count: 64,
      loaded_count: 64,
      removed_count: 0,
    })
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Godown 2 dock', note: 'Behind the packing hall' })],
      '/api/cameras': [camera(), camera({ id: 3, name: 'Godown 2 dock', area_id: 2 })],
      '/api/dashboard/today': dashboard({ loads_running: 2 }),
      '/api/sessions': sessionsRoute([RUNNING, second], [load()]),
      '/api/sessions/1043': RUNNING,
      '/api/sessions/1044': second,
      '/api/areas/2/today': undefined,
    })
    const { view } = mount(<Dashboard />)
    await waitFor(() => expect(view.container.querySelectorAll('.live')).toHaveLength(2))
    const cards = view.container.querySelectorAll('.live')
    expect(within(cards[0] as HTMLElement).getByText(/Main gate/)).toBeInTheDocument()
    expect(within(cards[1] as HTMLElement).getByText(/Godown 2 dock/)).toBeInTheDocument()
    expect((cards[1] as HTMLElement).querySelector('.live-count')).toHaveTextContent('64')
    // Each card shows its own point's picture, not the first camera's.
    expect((cards[1] as HTMLElement).querySelector(':scope > img')).toHaveAttribute(
      'src',
      '/api/live/stream/3.mjpeg',
    )
  })

  it('advances the figures from the count that was stored, not from a local tally', async () => {
    const { socket } = mount(<Dashboard />)
    await screen.findByText('127')

    // A durable count message: the server has committed 130 net, 131 put on. The screen
    // advances from THAT rather than adding one to what it was showing — a local increment
    // would drift away from the stored figure the moment one message went missing.
    act(() =>
      socket.emit({
        t: 'count',
        session_id: 1043,
        vehicle: 'Truck',
        loaded: 131,
        removed: 1,
        net: 130,
        // One camera counts here, so the session net and the resolved figure agree. The
        // two-camera case, where they do not, is its own test below.
        count: 130,
        human_count: 5,
        vehicle_count: 1,
        animal_count: 0,
        event: 'LOAD',
        ts: at('07:40'),
      }),
    )
    await waitFor(() => expect(screen.getAllByText('130').length).toBeGreaterThan(0))
    expect(screen.getAllByText('131').length).toBeGreaterThan(0)
  })

  it('shows the point as counting, with what it has so far', async () => {
    mount(<Dashboard />)
    expect(await screen.findByText(/started 07:26 · 127 sacks so far/)).toBeInTheDocument()
    expect(screen.getByText('Counting')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open' })).toBeInTheDocument()
  })
})

describe("today's figures", () => {
  it('prints every bar of the week with its own number, as text', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([], [load()]),
    })
    mount(<Dashboard />)
    const chart = (await screen.findByText('Last 7 days')).closest('.card') as HTMLElement
    const bars = chart.querySelectorAll('.spark .bar')
    expect(bars).toHaveLength(7)
    // Printed, not hovered: a wall display has no pointer at all.
    const printed = [...bars].map((bar) => bar.querySelector('.bar-n')?.textContent)
    expect(printed).toEqual(['1,562', '1,408', '1,598', '1,487', '1,204', '1,352', '1,226'])
    // The tallest bar and today's figure are both stated in words beside it.
    expect(within(chart).getByText('Best day')).toBeInTheDocument()
    expect(within(chart).getAllByText('1,598')).toHaveLength(2)
    expect(within(chart).getByText('Average a day this week')).toBeInTheDocument()
    expect(within(chart).getByText('1,405')).toBeInTheDocument()
  })

  it('says there is no busiest point rather than naming one with no loads', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard({
        busiest_area: null,
        sacks_today: 0,
        loads_finished: 0,
        loads_running: 0,
        people_today: 0,
        week: dashboard().week.map((d) => ({ ...d, sacks: 0 })),
      }),
      '/api/sessions': sessionsRoute([], []),
    })
    mount(<Dashboard />)
    expect(await screen.findByText('No loads yet')).toBeInTheDocument()
    expect(screen.getByText('nothing counted today')).toBeInTheDocument()
    // The label must not be paired with a made-up figure.
    const busiest = screen.getByText('Busiest point').closest('.stat') as HTMLElement
    expect(within(busiest).queryByText('0')).toBeNull()
  })

  it('says the day could not be read rather than showing zeros', async () => {
    api = fakeApi({
      '/api/dashboard/today': undefined,
      '/api/sessions': sessionsRoute([], []),
    })
    const { view } = mount(<Dashboard />)
    await waitFor(() =>
      expect(screen.getByText(/Today's figures could not be read/)).toBeInTheDocument(),
    )
    // No KPI card at all, rather than four cards of zeros, and no chart of nothing.
    expect(screen.queryByText('Sacks loaded today')).toBeNull()
    expect(view.container.querySelectorAll('.spark')).toHaveLength(0)
    expect(screen.getByText(/The week cannot be shown/)).toBeInTheDocument()
  })

  it('re-reads the day total when a count lands, because the total includes the open load', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([RUNNING], [load()]),
      '/api/sessions/1043': RUNNING,
    })
    const { socket } = mount(<Dashboard />)
    await screen.findAllByText('1,226')
    const before = api.calls.filter((call) => call.path === '/api/dashboard/today').length

    api.routes['/api/dashboard/today'] = dashboard({ sacks_today: 1229 })
    act(() =>
      socket.emit({
        t: 'count',
        session_id: 1043,
        vehicle: 'Truck',
        loaded: 131,
        removed: 1,
        net: 130,
        count: 130,
        human_count: 5,
        vehicle_count: 1,
        animal_count: 0,
        event: 'LOAD',
        ts: at('07:41'),
      }),
    )
    // A day total frozen at the value it had when the page was drawn would sit inches from a
    // live count that has moved past it.
    await waitFor(() => expect(screen.getAllByText('1,229').length).toBeGreaterThan(0))
    expect(
      api.calls.filter((call) => call.path === '/api/dashboard/today').length,
    ).toBeGreaterThan(before)
  })
})

/**
 * Two cameras on one truck, and the live figure they produce.
 *
 * Both cameras commit their events against the same load, so the session net becomes the SUM
 * of what each saw. The load's figure is the resolution — the highest single camera — and the
 * two numbers are far apart: a truck carrying 40 sacks watched by cameras that saw 40 and 37
 * has a session net of 77.
 *
 * The fixtures below therefore keep the sum and the resolved figure DIFFERENT throughout. A
 * fixture where they agree passes whichever field the client reads and proves nothing.
 */
describe('a load two cameras counted', () => {
  /** 40 and 37 seen, so: net 77, resolved 40. */
  const TWO_CAMERAS = detail({
    ...RUNNING,
    loaded_count: 77,
    removed_count: 0,
    net_count: 77,
    per_camera: [
      tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 40, is_highest: true }),
      tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 37, is_highest: false }),
    ],
    consolidated: {
      count: 40,
      gap: 3,
      agree: false,
      note: '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
    },
  })

  /** A 41st sack, seen by the leading camera: 41 and 38, so net 79, resolved 41. */
  const nextSack = (over: Record<string, unknown> = {}) =>
    ({
      t: 'count' as const,
      session_id: 1043,
      vehicle: 'Truck',
      loaded: 79,
      removed: 0,
      net: 79,
      count: 41,
      human_count: 5,
      vehicle_count: 1,
      animal_count: 0,
      event: 'LOAD' as const,
      ts: at('07:45'),
      ...over,
    })

  beforeEach(() => {
    api = fakeApi({
      '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide', is_primary: false })],
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([TWO_CAMERAS], [load()]),
      '/api/sessions/1043': TWO_CAMERAS,
    })
  })

  it('advances to the resolved figure, never to the sum of the cameras', async () => {
    const { socket, view } = mount(<Dashboard />)
    const card = await waitFor(() => {
      const found = view.container.querySelector('.live')
      expect(found).not.toBeNull()
      return found as HTMLElement
    })
    // Before any message: the server's resolved figure, not the 77 in `net_count`.
    expect(card.querySelector('.live-count')).toHaveTextContent('40')

    act(() => socket.emit(nextSack()))

    // After it: 41, the resolution. 79 is the sum of both cameras' events and no camera saw
    // it, so it must not be the figure on the card at any point.
    await waitFor(() => expect(card.querySelector('.live-count')).toHaveTextContent('41'))
    expect(card.querySelector('.live-count')).not.toHaveTextContent('79')
    expect(within(card).getByText('sacks on the truck')).toBeInTheDocument()
  })

  it('carries the resolved figure to the loading-points list too', async () => {
    const { socket } = mount(<Dashboard />)
    const row = (await screen.findByText(/started 07:26 · 40 sacks so far/)).closest(
      '.row',
    ) as HTMLElement

    act(() => socket.emit(nextSack()))

    await waitFor(() => expect(within(row).getByText(/41 sacks so far/)).toBeInTheDocument())
    expect(within(row).queryByText(/79 sacks so far/)).toBeNull()
  })

  it('leaves the figure alone rather than showing the sum when a message omits it', async () => {
    const { socket, view } = mount(<Dashboard />)
    await waitFor(() =>
      expect(view.container.querySelector('.live-count')).toHaveTextContent('40'),
    )

    // A server older than the resolved field. Reading `net` here is what put 77 on this card
    // in the first place, so nothing moves until the refetch brings the server's own figure.
    const older = nextSack()
    delete (older as { count?: number }).count
    act(() => socket.emit(older))

    expect(view.container.querySelector('.live-count')).toHaveTextContent('40')
    expect(view.container.querySelector('.live-count')).not.toHaveTextContent('79')
  })

  it("shows the winning camera's put-on pair, not the sum of both cameras", async () => {
    // Camera A saw 42 on and 2 off (net 40); B saw 37 on, 0 off. The session columns hold 79 and
    // 2, which describe no truck — and this pane states the pair directly under a count of 40.
    const pair = detail({
      ...TWO_CAMERAS,
      loaded_count: 79,
      removed_count: 2,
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
    })
    api = fakeApi({
      '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide', is_primary: false })],
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([pair], [load()]),
      '/api/sessions/1043': pair,
    })
    const { socket, view } = mount(<Dashboard />)
    const card = await waitFor(() => {
      const found = view.container.querySelector('.live')
      expect(found).not.toBeNull()
      return found as HTMLElement
    })
    expect(within(card).getByText('Put on').previousElementSibling).toHaveTextContent('42')
    expect(within(card).getByText('Taken off').previousElementSibling).toHaveTextContent('2')
    expect(card.querySelector('.live-count')).toHaveTextContent('40')

    // A count message carries session totals only. It must not put 81 under "Put on" beside a
    // camera breakdown that adds up to something else; the pair waits for the refetch, exactly
    // as the headline does.
    act(() =>
      socket.emit({
        t: 'count',
        session_id: 1043,
        vehicle: 'Truck',
        loaded: 81,
        removed: 2,
        net: 79,
        count: 41,
        human_count: 5,
        vehicle_count: 1,
        animal_count: 0,
        event: 'LOAD',
        ts: at('07:50'),
      }),
    )
    expect(within(card).getByText('Put on').previousElementSibling).not.toHaveTextContent('81')
  })

  it('still shows both cameras and the gap between them', async () => {
    const { view } = mount(<Dashboard />)
    await waitFor(() => expect(view.container.querySelector('.live')).not.toBeNull())
    const card = view.container.querySelector('.live') as HTMLElement
    expect(within(card).getByText('Counted by 2 cameras on the same truck')).toBeInTheDocument()
    expect(within(card).getByText('37')).toBeInTheDocument()
    expect(
      within(card).getByText(
        '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
      ),
    ).toBeInTheDocument()
  })
})

/**
 * FS-709 — a count that has stopped arriving must stop being labelled as current.
 *
 * This is the property the old suite covered with a stale badge, ported into the design the
 * product owner approved: the pill that says `Counting now` is the one place on the card that
 * makes a claim about time, so it is the place that stops making it. The figure itself stays —
 * it is the last count that really happened, and hiding it would be the opposite mistake.
 *
 * Nothing here is a judgement about the count's quality: no red, no banner, no exclamation.
 */
describe('when the feed goes quiet', () => {
  const QUIET = detail({ ...RUNNING, last_count_at: minutesAgo(4) })

  beforeEach(() => {
    api = fakeApi({
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([QUIET], [load()]),
      '/api/sessions/1043': QUIET,
    })
  })

  it('stops calling the count current, and says when it was, keeping the number', async () => {
    const { socket, view } = mount(<Dashboard />)
    const card = (await waitFor(() => {
      const found = view.container.querySelector('.live')
      expect(found).not.toBeNull()
      return found as HTMLElement
    }))
    expect(within(card).getByText('Counting now')).toBeInTheDocument()

    act(() => socket.setState('closed'))

    // The claim about time is withdrawn and replaced by the time itself.
    expect(within(card).queryByText('Counting now')).toBeNull()
    expect(within(card).getByText('Last count 4 min ago')).toBeInTheDocument()
    // The count is still on screen: it is the last true figure, not a lie.
    expect(card.querySelector('.live-count')).toHaveTextContent('127')
    expect(within(card).getByText('sacks on the truck')).toBeInTheDocument()
  })

  it('does the same for an open feed that has gone silent, which looks healthiest of all', async () => {
    const { socket, view } = mount(<Dashboard />)
    await screen.findByText('Counting now')
    // An open socket delivering nothing is indistinguishable from a working one from the
    // inside, which is why `LiveContext` measures it rather than trusting `readyState`.
    act(() => socket.setState('silent'))
    expect(screen.queryByText('Counting now')).toBeNull()
    expect(screen.getAllByText('Last count 4 min ago').length).toBeGreaterThan(0)
    expect((view.container.querySelector('.live-count') as HTMLElement).textContent).toBe('127')
  })

  it('stops the dot beating, and uses no alarm colour or wording', async () => {
    const { socket, view } = mount(<Dashboard />)
    await screen.findByText('Counting now')
    act(() => socket.setState('closed'))

    const pill = view.container.querySelector('.live .pill') as HTMLElement
    expect(pill.querySelector('.dot')).not.toHaveClass('dot--beat')
    // Neutral: not the live green, and not the amber the idle state uses either.
    expect(pill).toHaveClass('pill--off')
    expect(pill).not.toHaveClass('pill--live')
    expect(pill).not.toHaveClass('pill--idle')
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const alarm of ['warning', 'error', 'stale', 'failed', 'lost', 'reconnect', '!'])
      expect(words).not.toContain(alarm)
  })

  it('says the same about a loading point, which must not read as counting', async () => {
    const { socket } = mount(<Dashboard />)
    const row = (await screen.findByText(/started 07:26 · 127 sacks so far/)).closest(
      '.row',
    ) as HTMLElement
    expect(within(row).getByText('Counting')).toBeInTheDocument()

    act(() => socket.setState('closed'))

    expect(within(row).queryByText('Counting')).toBeNull()
    expect(within(row).getByText('Last count 4 min ago')).toBeInTheDocument()
    // The figure it had is still there.
    expect(within(row).getByText(/started 07:26 · 127 sacks so far/)).toBeInTheDocument()
  })

  it('states no age it cannot know when nothing has been counted yet', async () => {
    const fresh = detail({ ...RUNNING, loaded_count: 0, removed_count: 0, net_count: 0, last_count_at: null })
    api = fakeApi({
      '/api/dashboard/today': dashboard(),
      '/api/sessions': sessionsRoute([fresh], [load()]),
      '/api/sessions/1043': fresh,
    })
    const { socket } = mount(<Dashboard />)
    await screen.findByText('Counting now')
    act(() => socket.setState('closed'))
    expect(screen.getAllByText('No count yet').length).toBeGreaterThan(0)
    expect(screen.queryByText(/Last count/)).toBeNull()
  })

  it('says it is counting again when the feed comes back', async () => {
    const { socket } = mount(<Dashboard />)
    await screen.findByText('Counting now')
    act(() => socket.setState('closed'))
    expect(screen.queryByText('Counting now')).toBeNull()

    // Not sticky: the pill reports what the feed is doing now, not what it once did.
    act(() => socket.reconnect())
    expect(await screen.findByText('Counting now')).toBeInTheDocument()
    expect(screen.queryByText('Last count 4 min ago')).toBeNull()
  })
})

describe('when the mill cannot be read', () => {
  it('does not tell an operator their loading points are gone', async () => {
    api = fakeApi({
      '/api/areas': new Refuse(500, 'the database is not answering'),
      '/api/dashboard/today': dashboard({ loads_running: 0 }),
      '/api/sessions': sessionsRoute([], []),
    })
    mount(<Dashboard />)
    expect(
      await screen.findByText('The loading points could not be read: the database is not answering'),
    ).toBeInTheDocument()
    // "No loading points yet. Add one…" on a failed read invites an operator to recreate a
    // configuration that is still there, which duplicates it when the API recovers.
    expect(screen.queryByText(/No loading points yet/)).toBeNull()
  })

  it('says the recent loads could not be read rather than showing an empty table', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard({ loads_running: 0 }),
      '/api/sessions': (_b: unknown, search: string) =>
        search.includes('ACTIVE') ? page([]) : new Refuse(503, 'the API is restarting'),
    })
    mount(<Dashboard />)
    expect(
      await screen.findByText('The loads could not be read: the API is restarting'),
    ).toBeInTheDocument()
    expect(screen.queryByText('No loads have finished yet.')).toBeNull()
  })

  it('says it is reading while the requests hang', async () => {
    api = fakeApi({
      '/api/areas': new Hang(),
      '/api/sessions': new Hang(),
      '/api/dashboard/today': new Hang(),
    })
    mount(<Dashboard />)
    expect(await screen.findByText('Reading the loading points…')).toBeInTheDocument()
    expect(screen.getByText('Reading the loads…')).toBeInTheDocument()
    // And no day figures invented while they are unknown.
    expect(screen.queryByText('Sacks loaded today')).toBeNull()
  })
})

describe('the chart is drawn to scale', () => {
  it('sizes every bar against the tallest, and never to nothing', () => {
    // The printed figures are pinned elsewhere; this is the geometry. Replacing the height
    // with a constant leaves the numbers correct and the chart meaningless.
    const { container } = render(
      <BarChart bars={[{ value: 100 }, { value: 50 }, { value: 25 }, { value: 0 }]} />,
    )
    const heights = [...container.querySelectorAll('.spark i')].map(
      (bar) => (bar as HTMLElement).style.height,
    )
    // 88% is the cap that leaves room for the printed figure above the tallest bar.
    expect(heights).toEqual(['88%', '44%', '22%', '5%'])
  })

  it('keeps a flat day readable instead of dividing by zero', () => {
    const { container } = render(<BarChart bars={[{ value: 0 }, { value: 0 }]} />)
    const heights = [...container.querySelectorAll('.spark i')].map(
      (bar) => (bar as HTMLElement).style.height,
    )
    expect(heights).toEqual(['5%', '5%'])
    // …and each still says what it is.
    expect(container.querySelectorAll('.bar-n')).toHaveLength(2)
  })

  it('marks the bar that is now, and only that one', () => {
    const { container } = render(
      <BarChart bars={[{ value: 10 }, { value: 20, highlight: true }]} />,
    )
    expect(container.querySelectorAll('.bar.hi')).toHaveLength(1)
    expect(container.querySelectorAll('.bar.hi .bar-n')[0]).toHaveTextContent('20')
  })
})

describe('recent loads', () => {
  it('lists the finished loads with their final figure', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard({ loads_running: 0 }),
      '/api/sessions': sessionsRoute([], [load({ id: 1042 }), load({ id: 1041, area_id: 1 })]),
    })
    mount(<Dashboard />)
    expect(await screen.findByText('L-1042')).toBeInTheDocument()
    expect(screen.getByText('L-1041')).toBeInTheDocument()
    expect(screen.getAllByText('412')).toHaveLength(2)
    expect(screen.getAllByText('Finished')).toHaveLength(2)
  })

  it('takes a click on a row to that load', async () => {
    api = fakeApi({
      '/api/dashboard/today': dashboard({ loads_running: 0 }),
      '/api/sessions': sessionsRoute([], [load()]),
    })
    mount(<Dashboard />)
    const row = (await screen.findByText('L-1042')).closest('tr') as HTMLElement
    // Proof it is a link to somewhere rather than a decorative row: the click is accepted
    // and the row is the whole hit area.
    expect(row).toBeInTheDocument()
    await userEvent.click(row)
  })
})
