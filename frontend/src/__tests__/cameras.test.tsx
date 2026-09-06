/**
 * The camera screens.
 *
 * What is being pinned here is the difference between states that look the same and mean
 * different things: a camera that is not sending versus one waiting for a truck, a camera
 * that counts versus a second view of the same bay, a tick that saved versus a tick that
 * looked like it saved. Each of those pairs needs a different action from whoever is
 * standing there, so each is asserted as WORDS on the screen.
 */

import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { FIELD_WORDS, type CameraKind } from '../api/client'
import { countedByCameras, putOnTakenOff } from '../format'
import { CameraTile } from '../components/CameraTile'
import { PerCameraPane } from '../components/PerCamera'
import { PerCameraBuildUp, buildUps, soloEventIds } from '../components/PerCameraBuildUp'
import { EXAMPLE_ADDRESS, probeBudgetS, probeWords } from '../components/SetupDialogs'
import { CameraDetail } from '../pages/CameraDetail'
import { Cameras } from '../pages/Cameras'
import { CAMERA_POLL_MS, CAMERA_REFETCH_THROTTLE_MS } from '../hooks/useCameras'
import { KIND_CANDIDATES, KIND_WORDS } from '../yard'
import {
  area,
  areaToday,
  at,
  camera,
  detail,
  fakeApi,
  Hang,
  load,
  minutesAgo,
  mount,
  page,
  reconciled,
  tally,
  Refuse,
  type FakeApi,
} from './harness'

const RUNNING = detail({
  id: 1043,
  status: 'ACTIVE',
  started_at: at('07:26'),
  ended_at: null,
  duration_s: null,
  loaded_count: 128,
  removed_count: 1,
  net_count: 127,
})

const sessionsRoute =
  (open: unknown[], finished: unknown[] = []) =>
  (_body: unknown, search: string) =>
    page(search.includes('ACTIVE') ? open : finished)

let api: FakeApi

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
})

describe('a camera tile says which of four things is happening', () => {
  it('shows no picture, and says so, for a camera that is not sending', () => {
    const { view } = mount(
      <CameraTile
        camera={camera({ status: 'OFFLINE' })}
        pointName="Main gate"
        load={undefined}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText('No picture')).toBeInTheDocument()
    expect(screen.getByText('Offline')).toBeInTheDocument()
    // No <img> at all: a dead stream in an <img> is a black box that looks like a quiet bay.
    expect(view.container.querySelector('img')).toBeNull()
  })

  it('waits for a truck when it is connected and counting but no load is open', () => {
    const { view } = mount(
      <CameraTile camera={camera()} pointName="Main gate" load={undefined} onOpen={() => {}} />,
    )
    expect(screen.getByText('Waiting for a truck')).toBeInTheDocument()
    expect(screen.getByText('Main gate')).toBeInTheDocument()
    expect(view.container.querySelector('img')).toHaveAttribute('src', '/api/live/stream/1.mjpeg')
  })

  it('shows the running count on the picture while a load is open', () => {
    const { view } = mount(
      <CameraTile
        camera={camera()}
        pointName="Main gate"
        load={load({ id: 1043, status: 'ACTIVE', net_count: 127, corrected_net: null })}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText('Counting')).toBeInTheDocument()
    expect(view.container.querySelector('.cam-count')).toHaveTextContent('127')
  })

  it('says a second view does not count', () => {
    mount(
      <CameraTile
        camera={camera({ counts_sacks: false })}
        pointName="Main gate"
        load={load({ status: 'ACTIVE' })}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText('Watching')).toBeInTheDocument()
    // The tile carries the loading point and the status only — the explanatory clause was
    // removed at the owner's request, so "Watching" is what says this camera does not count.
    expect(screen.getByText('Main gate')).toBeInTheDocument()
    // A camera that does not count must not display a count.
    expect(screen.queryByText('412')).toBeNull()
  })
})

describe('the cameras screen', () => {
  it('lists every camera with its loading point', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard', note: 'Bulk despatch' })],
      '/api/cameras': [camera(), camera({ id: 4, name: 'Rear yard', area_id: 2, status: 'OFFLINE' })],
      '/api/sessions': sessionsRoute([]),
    })
    const { view } = mount(<Cameras />)
    await screen.findByText('Main gate — loading side')
    expect(view.container.querySelectorAll('.cam-tile')).toHaveLength(2)
    // The tile prints the point name on its own now, and this camera shares that name,
    // so 'Rear yard' legitimately appears more than once.
    expect(screen.getAllByText('Rear yard').length).toBeGreaterThan(0)
  })

  it('says there are no cameras rather than showing an empty grid', async () => {
    api = fakeApi({ '/api/cameras': [], '/api/sessions': sessionsRoute([]) })
    mount(<Cameras />)
    expect(
      await screen.findByText('No cameras yet. Add one and it will appear here.'),
    ).toBeInTheDocument()
  })

  it('adds a camera at a loading point that does not exist yet, keeping what was typed', async () => {
    // Stateful on purpose: the form has to come back to a point that now EXISTS in the list,
    // which is the part that breaks if the screen keeps its own copy of the areas.
    let areas = [area()]
    api = fakeApi({
      '/api/areas': () => areas,
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/areas': (body) => {
        const created = area({ id: 9, name: (body as { name: string }).name, note: '' })
        areas = [...areas, created]
        return created
      },
      'POST /api/cameras': (body) => camera({ ...(body as object), id: 12 }),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.type(screen.getByLabelText('Give it a name'), 'Godown 3 dock')
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), '__add')

    // The detour: the loading-point box opens on top.
    await userEvent.type(await screen.findByLabelText('Name it the way the yard calls it'), 'Godown 3')
    await userEvent.click(screen.getByRole('button', { name: 'Add loading point' }))

    // …and comes back with the camera form still filled in and the new point chosen.
    const nameField = await screen.findByLabelText('Give it a name')
    expect(nameField).toHaveValue('Godown 3 dock')
    expect(screen.getByLabelText('Which loading point')).toHaveValue('9')
  })

  /**
   * The FIRST loading point, added from the camera form on a mill that has none yet.
   *
   * Until a point exists `area_id` is null, so the dropdown's value was `__add` — the add
   * option was the one already showing. A native `<select>` raises no change event when the
   * option already selected is chosen again, so on the day a mill sets this up the single
   * control that adds its first point did nothing when clicked, and no camera could be added
   * at all. The sibling test above never caught it because it starts with a point already in
   * the list, so the add option is never what is pre-selected — a fixture kinder than a new
   * install. This one starts empty, the way a new install is.
   */
  it('opens the add-point box from the camera form on a mill with no points yet', async () => {
    api = fakeApi({
      '/api/areas': [],
      '/api/cameras': [],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    const select = screen.getByLabelText('Which loading point') as HTMLSelectElement
    // The add option must not be the one already selected, or clicking it changes nothing.
    expect(select.value).not.toBe('__add')
    // And choosing it opens the loading-point box — the click that has to work first of all.
    await userEvent.selectOptions(select, '__add')
    expect(await screen.findByLabelText('Name it the way the yard calls it')).toBeInTheDocument()
  })

  /**
   * SAC-82 — the push route, offered on the form rather than hidden in the database.
   *
   * The product owner's sentence was *"i just want that if i add a camera and put the rtsp
   * link and add means it should show the live camera like the mobile cam shown"*, and for a
   * camera on a mill LAN the form could not do it: the server pulls, and no address on that
   * cable is reachable from Azure. The route that works has been running on the pilot VM the
   * whole time and the only way to use it was to write a row into the database by hand.
   *
   * These four tests are the difference between offering it and describing it: the choice
   * exists, choosing it sends NO address to a DIFFERENT endpoint, the answer's publish target
   * reaches the screen, and a path the shipped ingest config does not already render says
   * what has to be run before publishing to it will be accepted at all — that last one is the
   * only warning an operator gets before a refused publish whose only symptom is at the
   * camera end. The pull case beside them is what stops a fix here becoming a regression
   * there — a camera that genuinely is routable must still be probed and stored exactly as
   * before.
   */
  const relayed = {
    camera: { ...camera({ id: 12, name: 'Mill gate' }), stream_url: 'rtsp://mediamtx:8554/phone/live' },
    relay: {
      path: 'phone/live',
      publish_url: 'rtmp://sackcount.example:1935/phone/live',
      publish_user_setting: 'MTX_PUBLISH_USER',
      publish_pass_setting: 'MTX_PUBLISH_PASS',
      config_command: './ops/make-ingest-config.sh',
      ready: true,
    },
  }

  it('offers sending the video to the server as a choice on the form', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    const choice = await screen.findByLabelText('How the video gets here')
    // In the operator's words: nothing here names a protocol, a container or a port.
    const options = [...choice.querySelectorAll('option')].map((o) => o.textContent ?? '')
    expect(options.some((text) => /cannot be reached from the internet/i.test(text))).toBe(true)
    // And pulling stays the default, because that is what every existing camera is.
    expect(choice).toHaveValue('PULL')
    expect(screen.getByLabelText('Camera address')).toBeInTheDocument()
  })

  it('sends no address at all when the camera is the one publishing', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras/relay': relayed,
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), '2')
    await userEvent.selectOptions(screen.getByLabelText('How the video gets here'), 'RELAY')
    // There is nothing to type, and the form must not ask for it: an address that works
    // from here is exactly what this operator does not have.
    expect(screen.queryByLabelText('Camera address')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    await waitFor(() =>
      expect(api.bodyOf('POST /api/cameras/relay')).toMatchObject({ area_id: 2, counts_sacks: true }),
    )
    // The pull endpoint was not called: a relayed camera must not be probed, because
    // nothing has published to it yet by definition.
    expect(api.calls.some((call) => call.path === '/api/cameras' && call.method === 'POST')).toBe(
      false,
    )
    expect(api.bodyOf('POST /api/cameras/relay')).not.toHaveProperty('stream_url')
  })

  it('shows where to publish, and names the setting the password is read from', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras/relay': relayed,
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('How the video gets here'), 'RELAY')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    // The generated address, in a field the operator can copy out of.
    expect(await screen.findByLabelText('Publish this camera to')).toHaveValue(
      'rtmp://sackcount.example:1935/phone/live',
    )
    // The NAME of the setting, never the secret itself: this screen has no login in front
    // of it, so a password on it is a password in every screenshot of it.
    expect(screen.getByText(/MTX_PUBLISH_PASS/)).toBeInTheDocument()
    // And nothing in THIS DIALOG makes the operator learn the internals — `mediamtx` is how
    // it is built. Scoped to the dialog and not to `document.body`, which is what it used to
    // be: `CameraDetail` renders `camera.stream_url` in its Address row, so a relayed
    // camera's own page does show `rtsp://mediamtx:8554/…` and always has. The body-wide
    // version passed only because this fake camera list has no relayed row in it — an
    // assertion broader than the product's guarantee, which review caught before a truthful
    // list turned it red for the wrong reason.
    const dialog = screen.getByRole('dialog', { name: "Send Mill gate's video here" })
    expect(dialog.textContent).not.toMatch(/mediamtx/i)
  })

  it('says what has to be run first when the path is not configured yet', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras/relay': {
        ...relayed,
        relay: {
          ...relayed.relay,
          path: 'cam2/live',
          publish_url: 'rtmp://sackcount.example:1935/cam2/live',
          config_command: 'add cam2/live to MTX_INGEST_PATHS in .env, then run ./ops/make-ingest-config.sh',
          ready: false,
        },
      },
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('How the video gets here'), 'RELAY')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    // A path the ingest server has not been told about is refused as unconfigured and the
    // only symptom is at the camera end, so this sentence is the whole difference between a
    // setup that works and one that fails with nothing explaining it.
    expect(await screen.findByText(/MTX_INGEST_PATHS/)).toBeInTheDocument()
  })

  /** Both cases assert the row that was WRITTEN, because that stored flag is what makes a
   *  camera part of the cross-check — and the screen it lands on renders from the response. */
  it('makes the first camera at a loading point count the sacks there', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': (body) => camera({ ...(body as object), id: 12 }),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), '2')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    // Rear yard has no camera yet, so this one counts.
    await waitFor(() => expect(api.bodyOf('POST /api/cameras')).toMatchObject({ counts_sacks: true }))
  })

  it('adds a later camera at the same point as a second view, not as a second counter', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': (body) => camera({ ...(body as object), id: 12 }),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), '1')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    // Main gate already has one. Two cameras counting is a deliberate cross-check, not an
    // accident of installation order, so this one goes in as a second view.
    await waitFor(() => expect(api.bodyOf('POST /api/cameras')).toMatchObject({ counts_sacks: false }))
  })

  /**
   * FS-101. The kind of camera is SENT, and the two kinds are not interchangeable.
   *
   * This screen used to send no kind at all, so the server applied its `RTSP` default to
   * every camera — and a phone typed the way this screen's own help text asks for it was
   * put through the single-fixed-URL probe and refused with "that address has no host in
   * it to dial", because a bare `host:port` is not an RTSP URL. The backend had resolved
   * phones by trying the IP Webcam app's endpoints in turn since SAC-68; the browser had
   * no way to ask for it, so half the cameras this product supports could not be added
   * from the only screen that adds cameras.
   *
   * Asserted as the request BODY rather than as a control being present, because a
   * selector that renders and is then dropped on the way out is the exact failure this
   * replaces.
   */
  /** The sentence under the address field. Found by the `e.g.` every version of it carries,
   *  so the query does not depend on the wording that is under test. */
  const helpText = () => screen.getByText(/e\.g\./).textContent ?? ''

  const addAt = async (point: string) => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': (body) => camera({ ...(body as object), id: 12 }),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), point)
  }

  it('sends RTSP for a CCTV camera, which is what the prefilled address is an example of', async () => {
    await addAt('2')
    expect(screen.getByLabelText('What kind of camera')).toHaveValue('RTSP')
    expect(screen.getByLabelText('Camera address')).toHaveValue('rtsp://192.168.1.70/stream1')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    await waitFor(() =>
      expect(api.bodyOf('POST /api/cameras')).toMatchObject({
        kind: 'RTSP',
        stream_url: 'rtsp://192.168.1.70/stream1',
      }),
    )
  })

  it('sends IPWEBCAM for a phone, and shows the address shape that kind accepts', async () => {
    await addAt('2')
    await userEvent.selectOptions(screen.getByLabelText('What kind of camera'), 'IPWEBCAM')
    // The example follows the kind, so the operator is never shown the one shape the
    // chosen kind refuses.
    expect(screen.getByLabelText('Camera address')).toHaveValue('192.168.1.42:8080')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    await waitFor(() =>
      expect(api.bodyOf('POST /api/cameras')).toMatchObject({
        kind: 'IPWEBCAM',
        stream_url: '192.168.1.42:8080',
      }),
    )
  })

  /**
   * The help under the address field describes THE CHOSEN KIND, and only it.
   *
   * Asserted on content rather than against `KIND_HELP` itself, because the mutation worth
   * being immune to is the two sentences being swapped — and a test that compares the
   * rendered text to the table entry passes happily while the table is wrong. So each kind is
   * pinned to something only that kind can honestly say: a full `rtsp://` URL for one, the
   * app's own name for the other.
   */
  it('explains the address shape of the kind that is chosen, and not the other one', async () => {
    await addAt('2')

    expect(helpText()).toContain(EXAMPLE_ADDRESS.RTSP)
    expect(helpText()).toContain('CCTV')
    expect(helpText()).not.toContain('IP Webcam')

    await userEvent.selectOptions(screen.getByLabelText('What kind of camera'), 'IPWEBCAM')
    expect(helpText()).toContain(EXAMPLE_ADDRESS.IPWEBCAM)
    expect(helpText()).toContain('IP Webcam app')
    expect(helpText()).not.toContain('rtsp://')
  })

  /**
   * `RTSP` covers the push route, and the help text has to say so.
   *
   * `sources.py` calls this kind "an ordinary CCTV camera, **or the ingest server a phone
   * pushes to**", and the server's own advice for the pilot's most likely failure — a camera
   * on the mill's cable, unreachable from the VM this stack runs on — is to push the stream
   * to an ingest server and put THAT URL in this field. Help text naming only "the CCTV
   * camera" tells the operator meeting that failure they are on the wrong screen.
   */
  it('does not describe RTSP more narrowly than the kind actually is', async () => {
    await addAt('2')
    expect(helpText()).toMatch(/ingest|pushed/)
  })

  /** A phone's address typed under the wrong kind and then corrected must survive the
   *  correction — that round trip is the whole reason the selector exists. */
  it('keeps an address the operator typed when the kind is corrected afterwards', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': (body) => camera({ ...(body as object), id: 12 }),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    await userEvent.selectOptions(screen.getByLabelText('Which loading point'), '2')
    const field = screen.getByLabelText('Camera address')
    await userEvent.clear(field)
    await userEvent.type(field, '10.0.0.9:8080')
    await userEvent.selectOptions(screen.getByLabelText('What kind of camera'), 'IPWEBCAM')
    expect(screen.getByLabelText('Camera address')).toHaveValue('10.0.0.9:8080')
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
    await waitFor(() =>
      expect(api.bodyOf('POST /api/cameras')).toMatchObject({
        kind: 'IPWEBCAM',
        stream_url: '10.0.0.9:8080',
      }),
    )
  })
})

/**
 * SAC-81. Adding a camera is a probe, not a save, and it takes as long as a probe takes.
 *
 * The mill owner's report of their first real camera was two things at once: *"it just say
 * adding and didnt add and didnt show any warning message i cant connect"*. Both halves are
 * about this screen. Measured on the deployed code, the request took **13.4 s** — and
 * `Adding…` for thirteen seconds with nothing moving is indistinguishable from a hang, so
 * they read it as one. Then when it did answer, the refusal that reached the screen was
 * "the stream could not be opened", which is the one sentence that fits a wrong password, a
 * wrong path, an unsupported codec, and an address this server has no route to.
 *
 * So both are asserted here as WORDS on the screen: a figure that moves while the wait
 * lasts, and afterwards the server's specific sentence rather than its generic headline.
 */
describe('adding a camera says what it is waiting for, and then what went wrong', () => {
  const openTheForm = async (address: string, kind?: CameraKind) => {
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))
    if (kind) await userEvent.selectOptions(screen.getByLabelText('What kind of camera'), kind)
    const field = screen.getByLabelText('Camera address')
    await userEvent.clear(field)
    await userEvent.type(field, address)
    await userEvent.click(screen.getByRole('button', { name: 'Add camera' }))
  }

  /**
   * The words a refusal names a field by are the words on the field.
   *
   * `FIELD_WORDS` exists because FastAPI names the schema's field — an operator was shown
   * `stream_url: String should have at least 1 character` beside a box labelled "Camera
   * address". A table of screen words is only worth having if it stays the screen's, so
   * every entry is looked up here as a rendered LABEL rather than compared to a string
   * written out twice.
   */
  it('names each field the way the form labels it', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<Cameras />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add a camera' }))

    for (const [field, words] of Object.entries(FIELD_WORDS)) {
      expect(screen.getByLabelText(words), `${field} → ${words}`).toBeInTheDocument()
    }
  })

  it('shows a refused field by its label and not by its column name', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      // The array shape FastAPI's own validation refusals arrive in.
      'POST /api/cameras': new Refuse(422, [
        { loc: ['body', 'stream_url'], msg: 'String should have at least 1 character' },
      ]),
    })
    await openTheForm('x')

    expect(
      await screen.findByText('Camera address: String should have at least 1 character'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/stream_url/)).toBeNull()
  })

  /** The figure the screen is showing, read back out of it. */
  const secondsShown = () => {
    const text = screen.getByText(/s so far/).textContent ?? ''
    const match = /(\d+)s so far/.exec(text)
    // Loudly, rather than returning NaN: a helper that silently yields NaN makes every
    // comparison below vacuously false and the test would pass against a missing figure.
    expect(match, `no elapsed figure found in: ${text}`).not.toBeNull()
    return Number(match?.[1])
  }

  it('counts the seconds off against the worst case, so a long wait is not read as a hang', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      api = fakeApi({
        '/api/areas': [area()],
        '/api/cameras': [camera()],
        '/api/sessions': sessionsRoute([]),
        // Never answers, which is what thirteen seconds looks like from here.
        'POST /api/cameras': new Hang(),
      })
      await openTheForm('rtsp://192.168.1.108:554/ch1')

      // What is being tried — the operator's own address, so a mistyped one is visible
      // while it is being waited on rather than after.
      expect(await screen.findByText('rtsp://192.168.1.108:554/ch1')).toBeInTheDocument()
      // And the bound, stated up front: 11 s = one candidate x (8 s decode + 3 s connect).
      // The number comes from the backend's own timeouts; `test_camera_sources.py` fails if
      // the two files stop agreeing about it.
      expect(screen.getByText(/up to about 11s/)).toBeInTheDocument()
      expect(screen.getByText(/8s to read a picture out of it/)).toBeInTheDocument()
      expect(secondsShown()).toBeLessThan(2)

      // The figure MOVES. A number that stops is a stopped clock that looks like a running
      // one, which is the thing this screen was already doing with the word "Adding".
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5_000)
      })
      expect(secondsShown()).toBeGreaterThanOrEqual(5)
    } finally {
      vi.useRealTimers()
    }
  })

  /**
   * The wait a PHONE is quoted is the wait a phone spends — three addresses, not one.
   *
   * Nothing rendered this for a phone before, and two independent errors lived in the gap.
   * The total was already per-kind, so a phone was correctly told 33s; the breakdown beside
   * it was not, and said *"8s to read a picture out of it, then 3s more"*. 8 + 3 is 11. A
   * screen whose numbers do not add up is a screen an operator stops believing, and those
   * two phases are the RTSP flow anyway: for a phone the classify pass never runs, because
   * `resolve_source` inspects each candidate BEFORE decoding it.
   */
  const budgetOf = (kind: CameraKind) => probeBudgetS(KIND_CANDIDATES[kind])

  it('quotes a phone the wait a phone spends, with a breakdown that adds up to it', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': new Hang(),
    })
    await openTheForm('192.168.1.42:8080', 'IPWEBCAM')

    // 33s = three addresses x (3s connect + 8s decode). Computed from the constants the
    // backend parity test pins, so a changed timeout does not have to be edited in here —
    // but a phone quoted the RTSP figure fails.
    const said = screen.getByText(/up to about/).textContent ?? ''
    expect(said).toContain(`up to about ${budgetOf('IPWEBCAM')}s`)
    expect(said).not.toContain(`up to about ${budgetOf('RTSP')}s`)
    // And the phases: three addresses tried in turn, which is what makes 33 out of 11.
    expect(said).toContain(`${KIND_CANDIDATES.IPWEBCAM} addresses`)
  })

  /**
   * How many addresses the sentence ITSELF says are tried, read back out of its words.
   *
   * `NaN` when neither phrasing is recognisable, so a rewrite that says nothing about the
   * count fails the assertions below rather than slipping past them.
   */
  const addressesStated = (words: string): number => {
    const several = words.match(/(\d+) addresses are tried one after another/)
    if (several) return Number(several[1])
    return /to read a picture out of it, then/.test(words) ? 1 : NaN
  }

  /**
   * The breakdown reconciles with the total, for every count — as arithmetic on the count
   * the sentence STATES, not the count it was built from.
   *
   * The defect was numbers that did not add up, so the assertion is the sum and not the
   * string. But `phases × candidates === probeBudgetS(candidates)` is an identity —
   * 33 = (8 + 3) × 3 — so the version of this test that multiplied by `candidates` passed
   * for **either** phrasing at **every** count: the single-address wording quoted to a
   * phone satisfied it exactly as well as the right one, which is a reconciliation that
   * cannot fail. Reading the count back out of the sentence is what makes the arithmetic
   * discriminating: it is the sentence being checked against itself, and the phrasings
   * disagree about the multiplier.
   */
  it.each([1, 2, 3])('states a wait its own phases add up to (%i addresses)', (candidates) => {
    const words = probeWords(candidates)
    const [stated, ...phases] = [...words.matchAll(/(\d+(?:\.\d+)?)s/g)].map((m) => Number(m[1]))

    expect(stated).toBe(probeBudgetS(candidates))
    expect(phases.length).toBeGreaterThan(0)
    // The sentence has to say how many addresses it is talking about, and it has to be
    // this many — one address described as three, or three as one, stops here.
    expect(addressesStated(words)).toBe(candidates)
    expect(phases.reduce((a, b) => a + b, 0) * addressesStated(words)).toBe(stated)
  })

  /**
   * And the phases described are the phases that kind really spends.
   *
   * One address is decoded and then, only if that failed, dialled to find out why —
   * `resolve_source`'s RTSP flow. Several addresses are each answered and then decoded, in
   * turn, and the classify pass never runs. Those are different sentences about different
   * code paths, and quoting the first beside a phone's total is the defect this pair of
   * tests exists for.
   */
  it.each([1, 2, 3])('describes the phases that count really spends (%i)', (candidates) => {
    const words = probeWords(candidates)

    if (candidates === 1) {
      expect(words).toContain('to read a picture out of it, then')
      expect(words).not.toContain('addresses are tried')
    } else {
      expect(words).toContain(`${candidates} addresses are tried one after another`)
      expect(words).not.toContain('read a picture out of it')
    }
  })

  it('shows the sentence that says WHICH failure it was, not the one that fits all of them', async () => {
    // The shape `create_camera` refuses with: a generic headline in `error` and the
    // diagnosis in `detail`. The client read `error` first and threw the rest away.
    const said =
      'rtsp://192.168.1.108:554/ch1 could not be opened: nothing at 192.168.1.108:554 ' +
      'answered within 3s (the decoder said: the stream could not be opened). This server ' +
      'cannot reach that address at all — no reply came back from it. See ops/first-camera.md §0b.'
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': new Refuse(422, {
        error: 'the stream could not be opened',
        detail: said,
        attempts: [
          {
            url: 'rtsp://…@192.168.1.108:554/ch1',
            ok: false,
            failure: 'unreachable',
            detail: 'nothing at 192.168.1.108:554 answered within 3s',
            status: null,
          },
        ],
        probe: {},
      }),
    })
    await openTheForm('rtsp://192.168.1.108:554/ch1')

    expect(await screen.findByText(said)).toBeInTheDocument()
    // The headline on its own must not be what the operator is left with: it is true of
    // every failure and therefore tells them nothing about this one.
    expect(screen.queryByText('the stream could not be opened')).toBeNull()
  })

  it('still shows the headline when that is the only thing the server sent', async () => {
    // Not every refusal carries a second sentence — the upload endpoints send only `error`
    // — and preferring the specific one must not drop the general one where it is all there
    // is. Otherwise the fix for a vague message becomes no message.
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera()],
      '/api/sessions': sessionsRoute([]),
      'POST /api/cameras': new Refuse(422, { error: 'area_id does not exist' }),
    })
    await openTheForm('rtsp://192.168.1.108:554/ch1')

    expect(await screen.findByText('area_id does not exist')).toBeInTheDocument()
  })
})

describe('one camera, with nothing being loaded', () => {
  it('offers a start button, and explains the alternative', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByRole('button', { name: /Start a load and count/ })).toBeEnabled()
    expect(screen.getByText(/a load starts on its own when a truck pulls in/)).toBeInTheDocument()
  })

  it('will not start a load on a camera that is not sending, and says which it is', async () => {
    api = fakeApi({
      '/api/cameras': [camera({ status: 'UNREACHABLE' })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText('No picture from this camera')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Start a load and count/ })).toBeDisabled()
  })

  it('shows today at this loading point, and says so when there is no average yet', async () => {
    api = fakeApi({
      '/api/sessions': sessionsRoute([]),
      '/api/areas/1/today': areaToday({
        sacks_today: 0,
        loads_finished: 0,
        avg_per_load: null,
        minutes_total: 0,
      }),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText('Today at Main gate')).toBeInTheDocument()
    const average = screen.getByText('Average a truck').closest('.stat') as HTMLElement
    // An average of nothing is not 0 — it is no average, and it says so.
    expect(within(average).getByText('nothing finished yet')).toBeInTheDocument()
    expect(within(average).queryByText('0')).toBeNull()
    expect(within(average).getByText('—')).toBeInTheDocument()
  })
})

describe('one camera, with a load being counted', () => {
  it('shows the load, its figures and the cameras that counted it', async () => {
    const two = detail({
      ...RUNNING,
      per_camera: [
        tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 127, is_highest: true }),
        tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 124, is_highest: false }),
      ],
      consolidated: {
        count: 127,
        gap: 3,
        agree: false,
        note: '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
      },
    })
    api = fakeApi({
      '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide' })],
      '/api/sessions': sessionsRoute([two]),
      '/api/sessions/1043': two,
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const card = (await screen.findByText('Loading now · started 07:26')).closest(
      '.card',
    ) as HTMLElement
    expect(within(card).getByText('Sacks on the truck')).toBeInTheDocument()
    expect(card.querySelector('.stat-value')).toHaveTextContent('127')
    expect(within(card).getByText('Counted by 2 cameras on this truck')).toBeInTheDocument()
    // The lower figure is shown too, with the gap named: a widening gap is how a mill learns
    // a camera needs moving.
    expect(within(card).getByText('Main gate — wide')).toBeInTheDocument()
    expect(within(card).getByText('124')).toBeInTheDocument()
    expect(
      within(card).getByText(
        '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Finish this load/ })).toBeInTheDocument()
  })

  it("states the winning camera's own put-on pair, not the session sum", async () => {
    const pair = detail({
      ...RUNNING,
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
    })
    api = fakeApi({
      '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide' })],
      '/api/sessions': sessionsRoute([pair]),
      '/api/sessions/1043': pair,
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const card = (await screen.findByText('Loading now · started 07:26')).closest(
      '.card',
    ) as HTMLElement
    // This card sits directly above the per-camera breakdown, so a session sum here would
    // contradict the rows beneath it.
    expect(within(card).getByText('Put on').nextElementSibling).toHaveTextContent('42')
    expect(within(card).getByText('Taken off').nextElementSibling).toHaveTextContent('2')
    expect(card.querySelector('.stat-value')).toHaveTextContent('40')
    expect(card.textContent).not.toContain('79')
  })

  it('refuses to stop the only camera counting here, and says why', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Stop counting on this camera' }))
    expect(screen.getByRole('status')).toHaveTextContent(
      'This is the only camera counting here — another one has to count first',
    )
    // Nothing was written.
    expect(api.calls.some((call) => call.method === 'PUT')).toBe(false)
    expect(screen.getByRole('button', { name: 'Stop counting on this camera' })).toBeInTheDocument()
  })

  it('lets a second camera be made to count as well, so the two cross-check', async () => {
    let cams = [camera(), camera({ id: 2, name: 'Main gate — wide', counts_sacks: false, is_primary: false })]
    api = fakeApi({
      '/api/cameras': () => cams,
      '/api/sessions': sessionsRoute([]),
      'PUT /api/cameras/2': (body) => {
        cams = [cams[0], { ...cams[1], ...(body as object) }]
        return cams[1]
      },
    })
    mount(<CameraDetail />, { route: '/cameras/2', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Count sacks on this camera' }))
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Stop counting on this camera' })).toBeInTheDocument(),
    )
    expect(screen.getByText('Yes')).toBeInTheDocument()
  })
})

describe('when the cameras cannot be read', () => {
  it('does not tell an operator the camera is gone when the request failed', async () => {
    api = fakeApi({
      '/api/cameras': new Refuse(500, 'the database is not answering'),
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(
      await screen.findByText('The cameras could not be read: the database is not answering'),
    ).toBeInTheDocument()
    // Being told to re-add a camera that exists is how a yard ends up with two rows for one phone.
    expect(screen.queryByText('That camera could not be found.')).toBeNull()
    // A way back, and a way to try again, rather than a dead end.
    expect(screen.getByRole('button', { name: '← All cameras' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('re-reads when asked, and shows the camera once it answers', async () => {
    let broken = true
    api = fakeApi({
      '/api/cameras': () => (broken ? new Refuse(503, 'restarting') : [camera()]),
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('The cameras could not be read: restarting')
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('This camera')).toBeInTheDocument()
  })

  it('says it is reading while the request hangs', async () => {
    api = fakeApi({ '/api/cameras': new Hang(), '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText('Reading the camera…')).toBeInTheDocument()
    expect(screen.queryByText('That camera could not be found.')).toBeNull()
  })

  it('still says a camera is missing when the list came back without it', async () => {
    api = fakeApi({ '/api/cameras': [camera({ id: 7 })], '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    // The read succeeded and camera 1 is not in it: that IS a missing camera.
    expect(await screen.findByText('That camera could not be found.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '← All cameras' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })
})

describe('two cameras on one truck, in the compact panel', () => {
  const rows = [
    tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 40, is_highest: true }),
    tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 37, is_highest: false }),
  ]
  const con = { count: 40, gap: 3, agree: false, note: '3 apart. Using the higher.' }

  it('renders nothing at all when only one camera counted', () => {
    // A cross-check panel listing one camera implies a comparison that never happened.
    const { container } = render(
      <PerCameraPane per_camera={[rows[0]]} consolidated={null} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when the server sent no consolidation, whatever the rows say', () => {
    const { container } = render(<PerCameraPane per_camera={rows} consolidated={null} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing when only one camera counted even if a consolidation arrived', () => {
    // Defensive: the contract says `consolidated` is null below two cameras. If that ever
    // slips, a "cross-check" naming a single camera is worse than nothing — it claims a
    // second opinion that does not exist.
    const { container } = render(
      <PerCameraPane per_camera={[rows[0]]} consolidated={{ ...con, gap: 0, agree: true }} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('names both cameras, the higher one marked, and the gap', () => {
    const { container } = render(<PerCameraPane per_camera={rows} consolidated={con} />)
    expect(screen.getByText('Counted by 2 cameras on the same truck')).toBeInTheDocument()
    const marked = container.querySelectorAll('.twocam-row.win')
    expect(marked).toHaveLength(1)
    expect(marked[0]).toHaveTextContent('Main gate — loading side')
    expect(marked[0]).toHaveTextContent('40')
    expect(screen.getByText('3 apart. Using the higher.')).toBeInTheDocument()
  })
})

describe('a camera screen when the feed goes quiet', () => {
  it('announces the change, so the one honesty signal is not silent to a screen reader', async () => {
    const quiet = detail({ ...RUNNING, last_count_at: minutesAgo(6) })
    api = fakeApi({ '/api/sessions': sessionsRoute([quiet]), '/api/sessions/1043': quiet })
    const { socket } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const head = (await screen.findByText('Loading now · started 07:26')).closest(
      '.card-head',
    ) as HTMLElement
    const pill = head.querySelector('.pill') as HTMLElement
    // A live region, so the change is read out rather than only shown by the dot stopping.
    expect(pill).toHaveAttribute('aria-live', 'polite')
    expect(pill).toHaveTextContent('Counting')

    act(() => socket.setState('closed'))

    // Same element, new words: that is what makes a polite region speak.
    expect(head.querySelector('.pill')).toHaveAttribute('aria-live', 'polite')
    expect(head.querySelector('.pill')).toHaveTextContent('Last count 6 min ago')
  })

  it('leaves the compact pills silent, so one change is not read out three times', () => {
    const { container } = mount(
      <CameraTile
        camera={camera()}
        pointName="Main gate"
        load={load({ id: 1043, status: 'ACTIVE', last_count_at: minutesAgo(2) })}
        onOpen={() => {}}
      />,
    ).view
    expect(container.querySelector('.pill')).not.toHaveAttribute('aria-live')
  })

  it('stops saying the load is counting, and keeps the figure it has', async () => {
    const quiet = detail({ ...RUNNING, last_count_at: minutesAgo(6) })
    api = fakeApi({ '/api/sessions': sessionsRoute([quiet]), '/api/sessions/1043': quiet })
    const { socket } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const head = (await screen.findByText('Loading now · started 07:26')).closest(
      '.card-head',
    ) as HTMLElement
    expect(within(head).getByText('Counting')).toBeInTheDocument()

    act(() => socket.setState('closed'))

    expect(within(head).queryByText('Counting')).toBeNull()
    expect(within(head).getByText('Last count 6 min ago')).toBeInTheDocument()
    // The figure stays, and so does the picture: what changed is the claim that it is current.
    expect(screen.getByText('Sacks on the truck').nextElementSibling).toHaveTextContent('127')
  })

  it('says the tile is not counting now either', async () => {
    const { socket } = mount(
      <CameraTile
        camera={camera()}
        pointName="Main gate"
        load={load({ id: 1043, status: 'ACTIVE', net_count: 127, last_count_at: minutesAgo(2) })}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText('Counting')).toBeInTheDocument()
    act(() => socket.setState('closed'))
    expect(screen.getByText('Last count 2 min ago')).toBeInTheDocument()
    // The count on the picture is still the last one that happened.
    expect(document.querySelector('.cam-count')).toHaveTextContent('127')
  })
})

describe('removing a camera', () => {
  it('asks first, before anything is removed', async () => {
    // SAC-124: the dialog's explainer paragraph was removed at the owner's request. It now
    // just asks — the confirm step, and no DELETE until the second click, are what matter.
    api = fakeApi({ '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Remove camera' }))
    expect(screen.getByText('Remove camera', { selector: '.card-title' })).toBeInTheDocument()
    // Nothing is gone until the second click.
    expect(api.calls.some((call) => call.method === 'DELETE')).toBe(false)
  })

  it('lets a mistaken click back out', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([]) })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Remove camera' }))
    await userEvent.click(screen.getByRole('button', { name: 'Keep it' }))
    // The dialog closes and nothing was deleted.
    await waitFor(() =>
      expect(screen.queryByText('Remove camera', { selector: '.card-title' })).toBeNull(),
    )
    expect(api.calls.some((call) => call.method === 'DELETE')).toBe(false)
    expect(screen.getByText('This camera')).toBeInTheDocument()
  })

  it('shows the server’s reason if a removal fails rather than pretending it worked', async () => {
    // A camera is always removable now (SAC-124), so this is no longer a 409 the server
    // raises — but a network error or a 500 still must surface in the dialog rather than
    // silently claiming success, and the box must stay open with the camera still there.
    api = fakeApi({
      '/api/sessions': sessionsRoute([]),
      'DELETE /api/cameras/1': new Refuse(500, 'the server could not remove it'),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: 'Remove camera' }))
    await userEvent.click(screen.getByRole('button', { name: 'Remove' }))
    expect(await screen.findByText('the server could not remove it')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove' })).toBeInTheDocument()
  })
})

describe('what an open load says about its own coverage', () => {
  it('states a footage gap and a truck that arrived loaded, as facts among the others', async () => {
    const gappy = detail({ ...RUNNING, has_unverified_gap: true, preexisting_sacks: true })
    api = fakeApi({ '/api/sessions': sessionsRoute([gappy]), '/api/sessions/1043': gappy })
    const { view } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const card = (await screen.findByText('Loading now · started 07:26')).closest(
      '.card',
    ) as HTMLElement
    // In the list of facts about the load, not as a banner over it.
    expect(within(card).getByText('Footage').nextElementSibling).toHaveTextContent('some is missing')
    expect(within(card).getByText('On arrival').nextElementSibling).toHaveTextContent(
      'already had sacks on it',
    )
    // The figure is untouched.
    expect(card.querySelector('.stat-value')).toHaveTextContent('127')
    expect(view.container.querySelector('[role="alert"]')).toBeNull()
  })

  it('says neither when there is nothing to say', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([RUNNING]), '/api/sessions/1043': RUNNING })
    const { view } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('Loading now · started 07:26')
    expect(screen.queryByText('Footage')).toBeNull()
    expect(screen.queryByText('On arrival')).toBeNull()
    expect(view.container.textContent).not.toContain('already had sacks')
  })
})

describe('a phone is a camera like any other', () => {
  /**
   * An IP Webcam phone comes back with `analysis_fps: null` and `below_floor: true`, and both
   * are correct: `CAP_PROP_FPS` on an MJPEG stream is a fabricated 25, so the backend reports
   * nothing rather than a made-up number, and the quality rule then follows from the 720p
   * stream. Neither belongs on screen. No rate is rendered anywhere in this product, so there
   * is no figure to coerce to 0 — and a phone must not be labelled second-rate for a field the
   * operator cannot act on.
   */
  const phone = camera({
    id: 1,
    name: 'Weighbridge phone',
    kind: 'IPWEBCAM',
    stream_url: 'http://192.168.1.44:8080/video',
    analysis_fps: null,
    below_floor: true,
  })

  it('shows no rate at all, rather than a zero or a made-up one', async () => {
    api = fakeApi({ '/api/cameras': [phone], '/api/sessions': sessionsRoute([]) })
    const { view } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('This camera')
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const rate of ['fps', 'frames', 'rate', '25.0', '0.0'])
      expect(words).not.toContain(rate)
  })

  it('says nothing about quality, and reads the same as any other camera', async () => {
    api = fakeApi({ '/api/cameras': [phone], '/api/sessions': sessionsRoute([]) })
    const { view } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('This camera')
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const badge of ['below', 'quality', 'poor', 'degraded', 'unreliable', 'not recommended'])
      expect(words).not.toContain(badge)
    // It is offered exactly as a CCTV camera is: a picture, the ticks, and a start button.
    expect(screen.getByRole('button', { name: /Start a load and count/ })).toBeEnabled()
    expect(view.container.querySelector('.camwrap img')).toHaveAttribute(
      'src',
      '/api/live/stream/1.mjpeg',
    )
    // What it is, said plainly, because it explains the odd-looking address above it.
    expect(screen.getByText('Phone running the IP Webcam app')).toBeInTheDocument()
  })

  it('shows a phone tile exactly as it shows any other', () => {
    const { view } = mount(
      <CameraTile camera={phone} pointName="Main gate" load={undefined} onOpen={() => {}} />,
    )
    expect(screen.getByText('Waiting for a truck')).toBeInTheDocument()
    expect((view.container.textContent ?? '').toLowerCase()).not.toContain('below')
  })
})

/**
 * Correcting the kind of a camera that is already on the system.
 *
 * `CameraPatch.kind` has been accepted by the API since SAC-65/SAC-68 and **nothing in this
 * app ever sent it**. That gap has rows behind it: until the add dialog started sending a
 * kind, the API applied its `RTSP` default to every camera, so every phone added from the
 * browser before this build is stored as a CCTV camera and probed as one fixed URL. Without a
 * control here the only way to correct one is to remove the camera and add it again, which
 * throws away its calibration and its place in the loads it has already counted — to change
 * one enum.
 */
describe('correcting what kind of camera a row is', () => {
  const stored = camera({ id: 1, name: 'Weighbridge phone', kind: 'RTSP' })

  const openCamera = async (routes: Record<string, unknown> = {}) => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [stored],
      '/api/sessions': sessionsRoute([]),
      ...routes,
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('This camera')
  }

  it('sends the new kind, and only that field', async () => {
    await openCamera({ 'PUT /api/cameras/1': (body: unknown) => camera({ ...(body as object) }) })
    const select = screen.getByLabelText('What kind of camera')
    expect(select).toHaveValue('RTSP')

    await userEvent.selectOptions(select, 'IPWEBCAM')

    // Exactly `{kind}`: the API refuses a field its schema does not know, so spreading the
    // fetched camera in here would be a 422 rather than a save.
    await waitFor(() => expect(api.bodyOf('PUT /api/cameras/1')).toEqual({ kind: 'IPWEBCAM' }))
    expect(screen.getByRole('status')).toHaveTextContent(KIND_WORDS.IPWEBCAM)
  })

  it('offers every kind the API has, so no camera is stuck as the wrong one', async () => {
    await openCamera()
    expect(
      [...screen.getByLabelText('What kind of camera').querySelectorAll('option')].map(
        (option) => option.textContent,
      ),
    ).toEqual(Object.values(KIND_WORDS))
  })

  it('keeps the stored kind showing and says why when the write is refused', async () => {
    await openCamera({ 'PUT /api/cameras/1': new Refuse(409, 'a load is open on this camera') })
    await userEvent.selectOptions(screen.getByLabelText('What kind of camera'), 'IPWEBCAM')

    await waitFor(() =>
      expect(screen.getByText('a load is open on this camera')).toBeInTheDocument(),
    )
    // Still RTSP, because the stored row never changed. A control that keeps the value it
    // failed to save is how an operator ends up sure a phone is being probed as a phone.
    expect(screen.getByLabelText('What kind of camera')).toHaveValue('RTSP')
    expect(screen.getByRole('status')).toHaveTextContent(/still a/)
  })
})

describe('what the page promises about loads starting on their own (SAC-80)', () => {
  it('keeps the promise where the server says it holds', async () => {
    api = fakeApi({
      '/api/areas': [area({ id: 1, name: 'Main gate', auto_sessions_possible: true })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(
      await screen.findByText(/a load starts on its own when a truck pulls in/),
    ).toBeInTheDocument()
  })

  it('withdraws it where every camera is pointed into the bed', async () => {
    // The server has always answered this — `auto_sessions_possible` — and no screen had
    // ever asked. So the promise was printed to every camera including the ones it is false
    // about, and a mill told loads start by themselves would wait for one that cannot come.
    api = fakeApi({
      '/api/areas': [area({ id: 1, name: 'Main gate', auto_sessions_possible: false })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText(/A load cannot start on its own at Main gate/)).toBeInTheDocument()
    expect(
      screen.queryByText(/a load starts on its own when a truck pulls in/),
    ).not.toBeInTheDocument()
  })

  it('says why, and what to do instead', async () => {
    api = fakeApi({
      '/api/areas': [area({ id: 1, name: 'Main gate', auto_sessions_possible: false })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const said = await screen.findByText(/A load cannot start on its own at Main gate/)
    expect(said.textContent).toContain('pointed into the bed')
    expect(said.textContent).toContain('started by hand')
  })

  it('does not call a whole-frame placeholder "traced" while the pill calls it otherwise', async () => {
    // `_auto_sessions_possible` asks only whether a bed has three or more points, so the
    // placeholder satisfies it. The first wording said "every camera here has a truck bed
    // traced" — which on this camera has the same page saying "bed covers everything" two
    // inches above, using the word the pill reserves for the healthy state.
    const WHOLE: [number, number][] = [[0.02, 0.02], [0.98, 0.02], [0.98, 0.98], [0.02, 0.98]]
    api = fakeApi({
      '/api/cameras': [
        camera({
          id: 1,
          calibration: {
            current: {
              loading_zone: WHOLE,
              bed_band: { y1: 0.3, y2: 0.9 },
              fixed_bed_zone: WHOLE,
              ref_frame: null,
              saved_at: '2026-08-26T18:00:00Z',
            },
            history: [],
          } as never,
        }),
      ],
      '/api/areas': [area({ id: 1, name: 'Main gate', auto_sessions_possible: false })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    const said = await screen.findByText(/A load cannot start on its own at Main gate/)
    expect(said.textContent).toContain('has a bed marked out')
    expect(said.textContent).not.toContain('traced')
    // The calibration card no longer carries a bed pill — the counting line replaced the bed
    // tracing — so only the auto-start wording is asserted here now.
  })
})

describe('the counting line, and every camera in the bay', () => {
  const WHOLE_FRAME: [number, number][] = [[0, 0], [1, 0], [1, 1], [0, 1]]
  const LINE = {
    a: [0.4, 0.05] as [number, number],
    b: [0.4, 0.95] as [number, number],
    inside: [0.9, 0.5] as [number, number],
  }

  // A stored line-only calibration: the watched part is the whole frame (never drawn), there
  // is no bed, and the counting line is what the camera counts against.
  const calLine = (line: typeof LINE | null) => ({
    current: {
      loading_zone: WHOLE_FRAME,
      bed_band: { y1: 0.3, y2: 0.95 },
      fixed_bed_zone: null,
      counting_line: line,
      ref_frame: null,
      saved_at: '2026-08-26T18:00:00Z',
    },
    history: [],
  })

  const twoCameras = (first: unknown, second: unknown) => {
    api = fakeApi({
      '/api/cameras': [
        camera({ id: 1, name: 'Over the line', calibration: first as never }),
        camera({ id: 2, name: 'Wide view', is_primary: false, calibration: second as never }),
      ],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
  }

  it('marks a camera with no line, and offers the tool', async () => {
    // The explanatory note was removed at the owner's request, so the pill is what states
    // which of the two states this camera is in.
    twoCameras(null, null)
    expect(await screen.findByText('The counting line')).toBeInTheDocument()
    expect(screen.getByText('no counting line')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Draw the counting line/ })).toBeInTheDocument()
  })

  it('shows a saved line as set', async () => {
    // The state the operator's own question was about: once the line is saved, the pill says
    // so. The second half of this test asserted that a "no counting line yet" note was gone;
    // the note itself was removed on 2026-08-31, so that assertion held over an empty set and
    // could never have failed. Deleted rather than left standing under a comment claiming it
    // pinned something. The pill is the one place that says this now.
    twoCameras(calLine(LINE), calLine(LINE))
    expect((await screen.findAllByText('counting line set')).length).toBeGreaterThan(0)
  })

  it('says none of the forbidden words in either line state', async () => {
    // The page's own trip-wire — 'below', and the quality words — has to hold in every state
    // the card can render, not just one. Line counting has two: no line, and a line set.
    for (const [name, calibration] of [
      ['none', null],
      ['set', calLine(LINE)],
    ] as [string, unknown][]) {
      cleanup()
      twoCameras(calibration, calLine(LINE))
      await screen.findByText('The counting line')
      const words = (document.body.textContent ?? '').toLowerCase()
      for (const badge of ['below', 'quality', 'poor', 'degraded', 'unreliable'])
        expect(words, `${name} says "${badge}"`).not.toContain(badge)
    }
  })

  it('does not offer the line tool on a camera that is not sending', async () => {
    // Every other picture on this page renders `NoPicture` once `isConnected` is false; a bare
    // <img> here would be the one place that kept a still frame under an invitation to draw a
    // line on it. A line drawn from memory is stored and then believed.
    api = fakeApi({
      '/api/cameras': [camera({ id: 1, status: 'UNREACHABLE', calibration: null })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText('The counting line')).toBeInTheDocument()
    expect(screen.getByText(/there is nothing to draw the line on yet/)).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Save the counting line/ }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Draw the counting line/ }),
    ).not.toBeInTheDocument()
  })

  it('sends the counting line and a whole-frame watched area, as fractions', async () => {
    // The line reopens from what is stored, so Save is live without a redraw. Every value on
    // the wire is a fraction — pixels through this endpoint were a real defect.
    twoCameras(calLine(LINE), calLine(LINE))
    await screen.findAllByText('counting line set')
    await userEvent.click(screen.getByRole('button', { name: /Save the counting line/ }))
    await waitFor(() => expect(api.bodyOf('PUT /api/cameras/1/calibration')).toBeTruthy())
    const body = api.bodyOf('PUT /api/cameras/1/calibration') as {
      loading_zone: number[][]
      fixed_bed_zone: unknown
      counting_line: { a: number[]; b: number[]; inside: number[] }
    }
    // No bed, the whole frame as the watched part, and the line's two ends unchanged.
    expect(body.fixed_bed_zone).toBeNull()
    expect(body.loading_zone).toEqual([[0, 0], [1, 0], [1, 1], [0, 1]])
    expect(body.counting_line.a).toEqual(LINE.a)
    expect(body.counting_line.b).toEqual(LINE.b)
    const vals = [
      ...body.loading_zone.flat(),
      ...body.counting_line.a,
      ...body.counting_line.b,
      ...body.counting_line.inside,
    ]
    expect(vals.every((v) => v >= 0 && v <= 1)).toBe(true)
  })

  it('will not save until the line has both ends', async () => {
    twoCameras(null, null)
    await screen.findByText('The counting line')
    expect(screen.getByRole('button', { name: /Save the counting line/ })).toBeDisabled()
  })

  it('does not put the tracer into "Saving…" when another control is saving', async () => {
    // The tracer's busy flag is its own, so a save from a different control cannot put its
    // button into "Saving…". TWO counting cameras, because the toggle refuses to turn the last
    // one off and returns before it ever sets a busy flag.
    api = fakeApi({
      '/api/cameras': [
        camera({ id: 1, name: 'Over the line', calibration: calLine(LINE) as never }),
        camera({ id: 2, name: 'Wide view', is_primary: false, counts_sacks: true }),
      ],
      '/api/sessions': sessionsRoute([]),
      'PUT /api/cameras/1': new Hang(),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findAllByText('counting line set')

    await userEvent.click(screen.getByRole('button', { name: /Stop counting on this camera/i }))
    // That request never answers, so the page-wide busy flag is stuck on — which is what makes
    // the assertion under it mean something.
    expect(screen.getByRole('button', { name: /Stop counting on this camera/i })).toBeDisabled()

    const save = screen.getByRole('button', { name: /Save the counting line/ })
    expect(save).toBeEnabled()
    expect(save.textContent).not.toContain('Saving')
  })

  it('shows the server’s refusal verbatim rather than a second wording of it', async () => {
    api = fakeApi({
      '/api/cameras': [camera({ id: 1, name: 'Over the line', calibration: calLine(LINE) as never })],
      '/api/sessions': sessionsRoute([]),
      // The server's real refusal for a degenerate counting line, shown verbatim. A backend
      // test (`TestTheScreenQuotesTheServerRatherThanAParaphrase`) asserts this exact sentence
      // is what `set_calibration` raises, so the fixture cannot drift into fiction.
      'PUT /api/cameras/1/calibration': new Refuse(
        422,
        "the counting line's two ends are in the same place, or the side marked as the truck is on the line itself — draw a line with two distinct ends and mark a side clearly to one side of it",
      ),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findAllByText('counting line set')
    await userEvent.click(screen.getByRole('button', { name: /Save the counting line/ }))
    expect(await screen.findByText(/two distinct ends/)).toBeInTheDocument()
  })
})

describe('what a camera screen never says', () => {
  it('names no model, no accuracy and no calibration', async () => {
    api = fakeApi({ '/api/sessions': sessionsRoute([RUNNING]), '/api/sessions/1043': RUNNING })
    const { view } = mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await screen.findByText('Loading now · started 07:26')
    const words = view.container.textContent ?? ''
    for (const banned of ['model', 'accuracy', 'precision', 'recall', 'calibrat', 'bring-up', 'frames/second'])
      expect(words.toLowerCase()).not.toContain(banned)
  })
})

/**
 * SAC-68 · AC6. A camera that has stopped sending must stop looking live.
 *
 * Measured in Chromium against the real relay, and it is the reason these two tests
 * exist: an `<img>` carrying `multipart/x-mixed-replace` fires `load` once, for the
 * first frame, and when the relay ends the response — five seconds after the worker
 * stops publishing — it fires NO `error`, because a frame was already decoded and that
 * makes the load a success. So `CameraPicture`'s `onError` never runs for a camera that
 * stops sending, and the tile kept its last frame under a green "Live" dot: the API said
 * OFFLINE 20 s after the worker was killed and the screen still said Live 65 s later.
 *
 * What takes the picture down is the camera's STATUS being re-read. Both paths are
 * pinned because they cover different deaths: a worker that stops (or a camera that goes
 * quiet under a live worker) announces itself on the socket, and a worker that is killed
 * outright announces nothing at all and is known only by its missing heartbeat.
 */
describe('a camera that stops sending stops looking live', () => {
  it('re-reads the cameras when a worker announces its status changed', async () => {
    let cameras = [camera({ status: 'OK' })]
    api = fakeApi({ '/api/cameras': () => cameras, '/api/sessions': sessionsRoute([]) })
    const { socket, view } = mount(<Cameras />)
    await screen.findByText('Main gate — loading side')
    expect(view.container.querySelector('img')).toHaveAttribute('src', '/api/live/stream/1.mjpeg')

    // The message every camera worker already publishes on `ws:cameras`, which nothing
    // in this application consumed.
    cameras = [camera({ status: 'OFFLINE' })]
    await act(async () => {
      socket.emit({ t: 'camera', camera_id: 1, status: 'OFFLINE' })
    })
    await waitFor(() => expect(screen.getByText('No picture')).toBeInTheDocument())
    expect(view.container.querySelector('img')).toBeNull()
  })

  it('re-reads them on a timer too, because a killed worker announces nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let cameras = [camera({ status: 'OK' })]
      api = fakeApi({ '/api/cameras': () => cameras, '/api/sessions': sessionsRoute([]) })
      const { view } = mount(<Cameras />)
      await screen.findByText('Main gate — loading side')
      expect(view.container.querySelector('img')).not.toBeNull()

      // No message: the process is gone. The API is the only one that knows, because the
      // heartbeat stopped.
      cameras = [camera({ status: 'OFFLINE' })]
      await act(async () => {
        await vi.advanceTimersByTimeAsync(CAMERA_POLL_MS + 1000)
      })
      await waitFor(() => expect(screen.getByText('No picture')).toBeInTheDocument())
      expect(view.container.querySelector('img')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })
})

/**
 * What keeping that list fresh costs, and how the two mechanisms above are sized.
 *
 * `camera` is not only a status message. `LiveReporter._write_rate` publishes one every
 * time a worker's measured analysis rate moves by 0.25 fps — per camera, continuously,
 * while nothing about the camera has changed — and `useCameras` is mounted on the
 * dashboard, on the camera list and on every camera's own screen. Re-reading the whole
 * list on each of them is a request every few seconds per running camera, which is the
 * cost `useLoads` already refuses for counts.
 *
 * The test above emits one message, so it cannot see this: one message is exactly the case
 * a throttle serves immediately. This one emits a burst.
 */
describe('keeping the camera list fresh does not become a request storm', () => {
  const camerasRead = () =>
    api.calls.filter((call) => call.method === 'GET' && call.path === '/api/cameras').length

  it('re-reads once for a burst of rate messages, not once per message', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      api = fakeApi({ '/api/cameras': () => [camera()], '/api/sessions': sessionsRoute([]) })
      const { socket } = mount(<Cameras />)
      await screen.findByText('Main gate — loading side')
      const onMount = camerasRead()

      // Twelve rate reports inside one throttle window, which is what a running worker
      // sounds like: the status never changes, only the measured fps.
      for (let i = 0; i < 12; i += 1) {
        await act(async () => {
          socket.emit({ t: 'camera', camera_id: 1, status: 'OK', analysis_fps: 11 + i * 0.3 })
          await vi.advanceTimersByTimeAsync(100)
        })
      }
      // One, for the first message. Not twelve, and not one per message thereafter.
      expect(camerasRead() - onMount).toBe(1)

      // The rest of the burst is owed one re-read, at the end of the window — deferred, not
      // dropped, because a status change hidden among rate reports would otherwise wait for
      // the poll.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(CAMERA_REFETCH_THROTTLE_MS)
      })
      expect(camerasRead() - onMount).toBe(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('still answers the next message at once, once the window has passed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let cameras = [camera({ status: 'OK' })]
      api = fakeApi({ '/api/cameras': () => cameras, '/api/sessions': sessionsRoute([]) })
      const { socket, view } = mount(<Cameras />)
      await screen.findByText('Main gate — loading side')

      // A rate report opens the window and closes again well inside it.
      await act(async () => {
        socket.emit({ t: 'camera', camera_id: 1, status: 'OK', analysis_fps: 11.4 })
        await vi.advanceTimersByTimeAsync(CAMERA_REFETCH_THROTTLE_MS + 1)
      })
      const before = camerasRead()

      // The throttle must not have made the fast path slow: this is the case the whole
      // message path exists for, and it is served on the message, not on the poll.
      cameras = [camera({ status: 'OFFLINE' })]
      await act(async () => {
        socket.emit({ t: 'camera', camera_id: 1, status: 'OFFLINE' })
      })
      expect(camerasRead() - before).toBe(1)
      await waitFor(() => expect(screen.getByText('No picture')).toBeInTheDocument())
      expect(view.container.querySelector('img')).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  /**
   * The poll's interval is sized against a constant in another language, and this is as much
   * of that as the frontend can honestly check.
   *
   * ASSERTED: that `CAMERA_POLL_MS` sits inside its stated bounds. The upper bound is the
   * point of the constant — a poll longer than the heartbeat TTL makes the screen the slow
   * half of the pair, so the worst case stops being "one TTL plus one interval". The lower
   * bound is the throttle: a poll shorter than the message window would itself be the storm
   * the throttle above exists to prevent, and would make it decoration.
   *
   * STILL ONLY A COMMENT: that 20 s is what `BEAT_TTL_S` actually is. It is a literal below,
   * hand-copied from `backend/app/core/heartbeat.py`, so RAISING BEAT_TTL_S ON THE BACKEND
   * STILL BREAKS THIS INVARIANT SILENTLY — only a change on this side can fail this test.
   * Two measured reasons it is not read from the file instead, neither of them fixable from
   * inside the files this change owns:
   *
   * * `import ttl from '../../../backend/app/core/heartbeat.py?raw'` is refused by Vite —
   *   `Error: Denied ID /…/backend/app/core/heartbeat.py`. The frontend has its own
   *   `package-lock.json`, so Vite's workspace root is `frontend/` and everything above it
   *   is outside `server.fs.allow`. Widening that is a change to `vite.config.ts`.
   * * `readFileSync` from `node:fs` runs, but fails `npm run lint`:
   *   `error TS2307: Cannot find module 'node:fs' or its corresponding type declarations` —
   *   there is no `@types/node` in this project. Adding it is a change to `package.json`.
   *
   * Either would turn this half into a real assertion. Copying the number and pretending
   * otherwise would not, so it is stated instead.
   */
  it('polls inside the bounds the constant is documented to sit in', () => {
    const BEAT_TTL_MS = 20_000
    expect(CAMERA_POLL_MS).toBeLessThan(BEAT_TTL_MS)
    expect(CAMERA_POLL_MS).toBeGreaterThan(CAMERA_REFETCH_THROTTLE_MS)
  })
})

describe('the reconciled figure on the load page (SAC-117)', () => {
  const rows = [
    tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 40, is_highest: true }),
    tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 37, is_highest: false }),
  ]
  const con = {
    count: 40,
    gap: 3,
    agree: false,
    note: '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
  }
  const rec = reconciled({
    net: 42,
    corroborated: 35,
    single_camera: 7,
    dropped_unconfident: 2,
    note: '42 sacks put on, counted once each across 2 cameras. Both cameras saw 35; 7 were seen by one camera only. 2 crossings seen by one camera were too unconfident to count.',
  })

  /* These used to render `PerCameraChart`, and passed for weeks while that component was
     imported by no page — so every sentence they asserted was reaching nobody. They now
     drive `PerCameraBuildUp`, which `LoadDetail` actually renders. A test that proves a
     string is produced does not prove anybody can read it, and the difference cost this
     branch three review rounds. */

  const T0 = new Date('2026-08-25T06:12:00Z').getTime()
  const ts = (ms: number) => new Date(T0 + ms).toISOString()
  const ev = (id: number, cam: number, ms: number) => ({
    id,
    camera_id: cam,
    track_id: id,
    vehicle_label: 'Truck',
    type: 'LOAD' as const,
    source: 'fsm',
    ts: ts(ms),
    confidence: 0.9,
    evidence_asset_id: null,
    video_ts: null,
  })

  const twoCameraLoad = (over: Record<string, unknown> = {}) =>
    detail({
      started_at: ts(0),
      ended_at: ts(240_000),
      per_camera: rows,
      consolidated: con,
      events: [ev(1, 1, 0), ev(2, 2, 200), ev(3, 1, 60_000)],
      ...over,
    })

  it('says nothing about a reconciliation on a load that has none', () => {
    // A load one camera watched, an upload, anything before SAC-117: the panel must not
    // invent a combined figure or a sentence about one.
    render(<PerCameraBuildUp load={twoCameraLoad({ reconciled: null })} />)
    expect(screen.queryByText(/counted once each/)).not.toBeInTheDocument()
  })

  it('still charts every camera beside the sentence, so the figure keeps its evidence', () => {
    const { container } = render(<PerCameraBuildUp load={twoCameraLoad({ reconciled: rec })} />)
    expect(container.querySelectorAll('.spark').length).toBeGreaterThan(0)
    expect(screen.getByText('Main gate — loading side')).toBeInTheDocument()
    expect(screen.getByText('Main gate — wide')).toBeInTheDocument()
  })
})

describe('one reconciled load, one number on every row (SAC-117)', () => {
  const rows = [
    tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 40, is_highest: true }),
    tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 37, is_highest: false }),
  ]
  const con = {
    count: 40,
    gap: 3,
    agree: false,
    note: '3 apart. Using the higher: a camera misses a sack, it does not invent one.',
  }
  const rec = reconciled({
    net: 42,
    corroborated: 35,
    single_camera: 7,
    dropped_unconfident: 2,
    note: '42 sacks put on, counted once each across 2 cameras. Both cameras saw 35; 7 were seen by one camera only.',
  })

  const T0b = new Date('2026-08-25T06:12:00Z').getTime()
  const tsb = (ms: number) => new Date(T0b + ms).toISOString()
  const evb = (id: number, cam: number, ms: number) => ({
    id, camera_id: cam, track_id: id, vehicle_label: 'Truck', type: 'LOAD' as const,
    source: 'fsm', ts: tsb(ms), confidence: 0.9, evidence_asset_id: null, video_ts: null,
  })
  const twoCameraLoad = (over: Record<string, unknown> = {}) =>
    detail({
      started_at: tsb(0),
      ended_at: tsb(240_000),
      per_camera: rows,
      consolidated: con,
      events: [evb(1, 1, 0), evb(2, 2, 200), evb(3, 1, 60_000)],
      ...over,
    })

  it('reports the reconciled figure where the page used to report the higher camera', () => {
    // The defect a review found: the headline showed 42 while "Counted" showed 40 and
    // "put on / taken off" showed 40 / 0 — so 42 did not equal 40 minus 0 on one page.
    const load = detail({ net_count: 77, corrected_net: null })
    const reconciled = { ...load, per_camera: rows, consolidated: con, reconciled: rec }
    expect(countedByCameras(reconciled)).toBe(42)
    const pair = putOnTakenOff(reconciled)
    expect(pair.loaded).toBe(42)
    expect(pair.removed).toBe(0)
    // and the sentence adds up: 42 = 42 - 0
    expect((pair.loaded as number) - (pair.removed as number)).toBe(countedByCameras(reconciled))
  })

  it('still reports the higher camera for a load that was never reconciled', () => {
    const load = detail({ net_count: 77 })
    const unreconciled = { ...load, per_camera: rows, consolidated: con, reconciled: null }
    expect(countedByCameras(unreconciled)).toBe(40)
    expect(putOnTakenOff(unreconciled).loaded).toBe(rows[0].loaded_count)
  })

  it('keeps saying a correction is in force, over the reconciled figure too', () => {
    // `_consolidate` gained a correction clause because a screen printed "Using the higher"
    // beside a count that came from neither camera. Showing the reconciled sentence alone
    // is the same defect with a new number in it.
    render(
      <PerCameraBuildUp load={twoCameraLoad({ reconciled: rec, corrected_net: 41 })} />,
    )
    expect(screen.getByText(/correction entered by hand/)).toBeInTheDocument()
  })

  it('does not mention a correction when none was made', () => {
    render(
      <PerCameraBuildUp load={twoCameraLoad({ reconciled: rec })} />,
    )
    expect(screen.queryByText(/correction entered by hand/)).not.toBeInTheDocument()
  })
})

describe('how each camera counted, on a load two cameras watched (SAC-117)', () => {
  const at = (ms: number) => new Date(new Date('2026-08-26T06:00:00Z').getTime() + ms).toISOString()
  const ev = (id: number, cam: number, ms: number, type: 'LOAD' | 'REMOVE' = 'LOAD') => ({
    id, camera_id: cam, track_id: id, vehicle_label: 'v', type, source: 'LIVE',
    ts: at(ms), confidence: 0.9, evidence_asset_id: null, video_ts: null,
  })
  const cams = [
    tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 4, is_highest: true }),
    tally({ camera_id: 2, camera_name: 'Main gate — wide', net_count: 3, is_highest: false }),
  ]

  it('finds the crossings no other camera corroborated', () => {
    // Three sacks both cameras saw within the window, and one camera 1 saw alone. Only the
    // lone one is solo — the pairing is what the highlight means.
    const events = [
      ev(1, 1, 0), ev(2, 2, 200),
      ev(3, 1, 60_000), ev(4, 2, 60_200),
      ev(5, 1, 120_000), ev(6, 2, 120_150),
      ev(7, 1, 180_000),
    ]
    const solo = soloEventIds(events)
    expect([...solo]).toEqual([7])
  })

  it('does not pair two crossings from the SAME camera', () => {
    // Two events 200ms apart on ONE camera corroborate nothing: the camera cannot confirm
    // itself, and treating it as paired would hide a figure resting on one camera's word.
    const solo = soloEventIds([ev(1, 1, 0), ev(2, 1, 200)])
    expect(solo.size).toBe(2)
  })

  it('shades the bar holding a sack only one camera saw, and leaves the rest plain', () => {
    const load = detail({
      started_at: at(0),
      ended_at: at(240_000),
      per_camera: cams,
      events: [
        ev(1, 1, 0), ev(2, 2, 200),
        ev(3, 1, 60_000), ev(4, 2, 60_200),
        ev(5, 1, 120_000), ev(6, 2, 120_150),
        ev(7, 1, 180_000),
      ],
    })
    const rows = buildUps(load, cams)
    const camOne = rows.find((r) => r.cameraId === 1)!
    expect(camOne.solo).toBe(1)
    expect(camOne.bars!.filter((b) => b.highlight).length).toBe(1)
    // Camera 2 saw nothing alone, so nothing of its chart is shaded.
    const camTwo = rows.find((r) => r.cameraId === 2)!
    expect(camTwo.solo).toBe(0)
    expect(camTwo.bars!.some((b) => b.highlight)).toBe(false)
  })

  it('names a camera that went offline mid-load and says so, instead of leaving it out', () => {
    // An absent chart reads as "this camera was not on the load". "It was on the load and
    // went offline" is a different claim, and the one that means sacks may be missing.
    const load = detail({
      started_at: at(0),
      ended_at: at(120_000),
      per_camera: cams,
      events: [ev(1, 1, 0), ev(3, 1, 60_000)],
      alerts: [
        {
          id: 9, session_id: 1, camera_id: 2, code: 'CAMERA_OFFLINE', severity: 'red',
          message: 'Camera Offline', started_at: at(0), ended_at: null,
          evidence_asset_id: null, reviewed_at: null, extra: null,
        } as never,
      ],
    })
    const rows = buildUps(load, cams)
    const silent = rows.find((r) => r.cameraId === 2)!
    expect(silent.bars).toBeNull()
    expect(silent.reason).toContain('offline during this load')
    expect(silent.reason).toContain('sacks may have passed unseen')
  })

  it('says a silent camera counted nothing when the load records no reason', () => {
    const load = detail({
      started_at: at(0), ended_at: at(60_000), per_camera: cams, events: [ev(1, 1, 0)],
    })
    const silent = buildUps(load, cams).find((r) => r.cameraId === 2)!
    expect(silent.reason).toBe('counted nothing on this load')
  })

  it('renders nothing at all when one camera watched the load', () => {
    // One camera is not a comparison, and the load's own build-up chart above already says
    // everything there is to say about it.
    const load = detail({ per_camera: [cams[0]], events: [ev(1, 1, 0)] })
    const { container } = render(<PerCameraBuildUp load={load} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('prints the fault BESIDE a chart when the camera counted and then dropped off', () => {
    // The case a missing chart does not cover, and the one most likely to lose sacks: this
    // camera counted for the first minute of a four-minute load and then went offline. Its
    // chart is bars followed by a flat tail — which is exactly what a quiet spell on the
    // truck looks like — so the alert has to be printed against it, not only in place of a
    // chart it does have.
    const load = detail({
      started_at: at(0),
      ended_at: at(240_000),
      per_camera: cams,
      events: [
        ev(1, 1, 0), ev(2, 2, 200),
        ev(3, 1, 60_000), ev(4, 2, 60_200),
        ev(5, 1, 120_000),
        ev(7, 1, 180_000),
      ],
      alerts: [
        {
          id: 9, session_id: 1, camera_id: 2, code: 'CAMERA_OFFLINE', severity: 'red',
          message: 'Camera Offline', started_at: at(70_000), ended_at: null,
          evidence_asset_id: null, reviewed_at: null, extra: null,
        } as never,
      ],
    })
    const dropped = buildUps(load, cams).find((r) => r.cameraId === 2)!
    // It HAS a chart — and it still carries the reason.
    expect(dropped.bars).not.toBeNull()
    expect(dropped.fault).toContain('offline during this load')
    expect(dropped.reason).toBeNull()
    // And it REACHES the screen. Restored 2026-08-31: without this the assertions above test
    // `buildUps` alone, so deleting the line that renders `row.fault` — which is exactly what
    // this branch did once and review caught — passes every test in the file.
    const { container } = render(<PerCameraBuildUp load={load} />)
    expect(container.querySelector('.sub--fault')?.textContent).toContain('offline during this load')
  })

  it('does not print the fault twice when the camera has no chart either', () => {
    // With no chart the reason already stands in the chart's place, so repeating it under
    // the name would say the same sentence twice about the same camera.
    const load = detail({
      started_at: at(0),
      ended_at: at(120_000),
      per_camera: cams,
      events: [ev(1, 1, 0), ev(3, 1, 60_000)],
      alerts: [
        {
          id: 9, session_id: 1, camera_id: 2, code: 'CAMERA_OFFLINE', severity: 'red',
          message: 'Camera Offline', started_at: at(0), ended_at: null,
          evidence_asset_id: null, reviewed_at: null, extra: null,
        } as never,
      ],
    })
    render(<PerCameraBuildUp load={load} />)
    expect(screen.getAllByText(/offline during this load/)).toHaveLength(1)
  })

  it("leaves a working camera's row free of any fault line", () => {
    const load = detail({
      started_at: at(0), ended_at: at(120_000), per_camera: cams,
      events: [ev(1, 1, 0), ev(2, 2, 200), ev(3, 1, 60_000), ev(4, 2, 60_200)],
    })
    const rows = buildUps(load, cams)
    expect(rows.every((r) => r.fault === null)).toBe(true)
    const { container } = render(<PerCameraBuildUp load={load} />)
    expect(container.querySelectorAll('.sub--fault')).toHaveLength(0)
  })

  it('draws a chart per camera and names each one', () => {
    const load = detail({
      started_at: at(0), ended_at: at(180_000), per_camera: cams,
      consolidated: { count: 4, gap: 1, agree: false, note: '1 apart.' },
      events: [ev(1, 1, 0), ev(2, 2, 200), ev(3, 1, 60_000), ev(4, 2, 60_200), ev(5, 1, 120_000)],
    })
    const { container } = render(<PerCameraBuildUp load={load} />)
    expect(container.querySelectorAll('.spark')).toHaveLength(2)
    expect(screen.getByText('Main gate — loading side')).toBeInTheDocument()
    expect(screen.getByText('Main gate — wide')).toBeInTheDocument()
  })
})
