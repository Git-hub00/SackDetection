/**
 * A failure has to say what it was and what to do about it — on the screen.
 *
 * The audit behind this file is `docs/failure-messages.md`. Every case here is the same
 * defect in a different place: **the server worked out a specific diagnosis, wrote it for an
 * operator, and the browser threw it away before anything rendered it.** That is exactly how
 * SAC-81's camera fix was lost, and these tests assert on the words a person reads.
 *
 * Four fixes are pinned:
 *
 * * **The camera's banners.** `CameraOut.banners` has carried up to five sentences per
 *   camera since it was written, and nothing rendered any of them. The operator got
 *   `Offline` and `No picture` for a phone nobody had pressed start on, a service that was
 *   not running, a camera being analysed too slowly to count, and a camera that had been
 *   knocked out of position.
 * * **The count-sacks toggle.** Its failure wrote into a state whose only renderer sits in a
 *   card that is not mounted while a load is running, and it did not toast either. The
 *   button appeared to do nothing.
 * * **A load that cannot be started.** Three situations, one greyed button, one sentence.
 * * **A backend that is not answering.** Every screen printed the browser's own words:
 *   *"The loads could not be read: Failed to fetch"*.
 */

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  NO_RESPONSE,
  NO_RESPONSE_MESSAGE,
  api,
  refusalMessage,
  type CameraKind,
} from '../api/client'
import { CameraBanners } from '../components/CameraBanners'
import { CameraTile } from '../components/CameraTile'
import { CameraDetail } from '../pages/CameraDetail'
import { Dashboard } from '../pages/Dashboard'
import { Loads } from '../pages/Loads'
import { cannotStartHere } from '../yard'
import {
  area,
  areaToday,
  camera,
  dashboard,
  fakeApi,
  load,
  mount,
  page,
  Refuse,
} from './harness'

/** The five sentences the server can send about one camera, in its own words. */
const OFFLINE = 'Camera Offline — Sack Count May Be Incomplete'
const WAITING = 'Waiting for the camera to start — no video yet'
const NO_WORKER = 'No worker is processing this camera — nothing is being counted'
const SLOW = 'Analysing at 2.1 fps — only 3 looks per sack, counts may be low (needs 5 fps)'
const POOR_VIEW = 'Poor Camera View — Counting Accuracy May Be Affected'
const A_FAULT =
  'no detector weights found. Looked at: config model.active, the active row in ' +
  'model_versions, and models/. Register one with training/register.py --activate. ' +
  'This camera has stopped counting until that is fixed.'

const sessionsRoute =
  (open: unknown[], finished: unknown[] = []) =>
  (_body: unknown, search: string) =>
    page(search.includes('ACTIVE') ? open : finished)

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
})

describe('what the server says about a camera reaches the screen', () => {
  it('renders each sentence verbatim', () => {
    render(<CameraBanners camera={{ banners: [WAITING, SLOW] }} />)
    // Verbatim, for the reason the counting-region notes are: the words are the value, and
    // re-wording them here would give the mill two versions of one fact.
    expect(screen.getByText(WAITING)).toBeInTheDocument()
    expect(screen.getByText(SLOW)).toBeInTheDocument()
  })

  it('says nothing at all when there is nothing to say', () => {
    const { container } = render(<CameraBanners camera={{ banners: [] }} />)
    expect(container.textContent).toBe('')
  })

  it('drops a blank sentence rather than rendering an empty line', () => {
    // An empty banner reads as a message that failed to load — a new way of saying nothing.
    const { container } = render(<CameraBanners camera={{ banners: ['  ', ''] }} />)
    expect(container.textContent).toBe('')
  })

  it('tells the grid tile a phone is waiting rather than leaving it at Offline', () => {
    mount(
      <CameraTile
        camera={camera({ status: 'OFFLINE', banners: [WAITING] })}
        pointName="Main gate"
        load={undefined}
        onOpen={() => {}}
      />,
    )
    // The tile's badge still says Offline, which is true. What was missing is the sentence
    // that says which kind of offline — and SAC-48 exists because "offline" here starts a
    // hunt for a network fault on a phone somebody simply has not pressed start on.
    expect(screen.getByText('Offline')).toBeInTheDocument()
    expect(screen.getByText(WAITING)).toBeInTheDocument()
  })

  it('tells the grid tile a service is not running, which is not a cable', () => {
    mount(
      <CameraTile
        camera={camera({ status: 'OFFLINE', banners: [OFFLINE, NO_WORKER] })}
        pointName="Main gate"
        load={undefined}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText(NO_WORKER)).toBeInTheDocument()
  })

  it('warns on the grid tile that a camera which looks live is counting low', () => {
    // The worst of the five, because nothing else on the screen is wrong: the picture is
    // live, the dot is green, the count is moving, and it is moving too slowly to be right.
    mount(
      <CameraTile
        camera={camera({ status: 'OK', analysis_fps: 2.1, banners: [SLOW] })}
        pointName="Main gate"
        load={load({ status: 'ACTIVE', net_count: 40 })}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText(SLOW)).toBeInTheDocument()
  })

  it('warns on the grid tile that a camera sending a picture has been knocked', () => {
    // POOR_VIEW is treated as connected, so this tile shows the picture and a green Live
    // dot. Without the sentence a camera whose calibrated bed is now wrong looks healthy.
    mount(
      <CameraTile
        camera={camera({ status: 'POOR_VIEW', banners: [POOR_VIEW] })}
        pointName="Main gate"
        load={undefined}
        onOpen={() => {}}
      />,
    )
    expect(screen.getByText(POOR_VIEW)).toBeInTheDocument()
  })

  it("puts the worker's own reason on the camera's page instead of No picture alone", async () => {
    fakeApi({
      '/api/cameras': [camera({ status: 'OFFLINE', banners: [A_FAULT] })],
      '/api/sessions': sessionsRoute([]),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText('No picture from this camera')).toBeInTheDocument()
    // This is the sentence that was going to stderr as a traceback while the screen said
    // the camera was offline, and it names a file on the server rather than the camera.
    expect(screen.getByText(A_FAULT)).toBeInTheDocument()
  })

  it('shows a warning on the camera page even when the picture is fine', async () => {
    fakeApi({
      '/api/cameras': [camera({ status: 'OK', analysis_fps: 2.1, banners: [SLOW] })],
      '/api/sessions': sessionsRoute([]),
      '/api/areas/1/today': areaToday(),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    expect(await screen.findByText(SLOW)).toBeInTheDocument()
  })
})

describe('a setting that did not save says so', () => {
  const running = load({ id: 1043, status: 'ACTIVE', area_id: 1, net_count: 12 })

  it('reports the failure while a load is running, where it used to report nothing', async () => {
    fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [camera({ counts_sacks: false })],
      '/api/sessions': sessionsRoute([running]),
      '/api/sessions/1043': running,
      '/api/areas/1/today': areaToday(),
      'PUT /api/cameras/1': new Refuse(500, 'the database is not accepting writes'),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(await screen.findByRole('button', { name: /Count sacks on this camera/ }))

    // Both. The toast says what did NOT happen — an operator pressed a button and has to
    // know the setting did not move — and the note keeps the server's reason on screen once
    // the toast has gone. Before this, neither existed while a load was running.
    await waitFor(() =>
      expect(screen.getByText('the database is not accepting writes')).toBeInTheDocument(),
    )
    expect(screen.getByRole('status')).toHaveTextContent(/still does not count/)
  })

  it('leaves the stored answer showing rather than the one that was attempted', async () => {
    // Two counting cameras, so switching this one off is allowed to reach the server and be
    // refused there. The belief this protects is the one that matters: an operator who
    // pressed the button and saw nothing would go away sure this camera had stopped
    // counting towards the load, when it is still counting.
    fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [
        camera({ counts_sacks: true }),
        camera({ id: 2, name: 'Main gate — far side', counts_sacks: true }),
      ],
      '/api/sessions': sessionsRoute([running]),
      '/api/sessions/1043': running,
      '/api/areas/1/today': areaToday(),
      'PUT /api/cameras/1': new Refuse(500, 'the database is not accepting writes'),
    })
    mount(<CameraDetail />, { route: '/cameras/1', path: '/cameras/:id' })
    await userEvent.click(
      await screen.findByRole('button', { name: /Stop counting on this camera/ }),
    )
    await waitFor(() =>
      expect(screen.getByText('the database is not accepting writes')).toBeInTheDocument(),
    )
    // Still "Yes", because the stored row never changed. And the toast says so in the words
    // of what is still true rather than of what was attempted.
    expect(screen.getByText('Yes')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent(/is still counting/)
  })
})

describe('a load that cannot be started says which of three things is wrong', () => {
  it('says to add a camera when the point has none', () => {
    expect(cannotStartHere([], 1)).toMatch(/No camera is attached to this loading point/)
  })

  it('says to switch counting on when a camera is there but does not count', () => {
    const said = cannotStartHere([camera({ counts_sacks: false })], 1)
    expect(said).toMatch(/No camera here is set to count sacks/)
  })

  it('says to check the camera when the one that counts is not sending', () => {
    const said = cannotStartHere([camera({ counts_sacks: true, status: 'OFFLINE' })], 1)
    expect(said).toMatch(/not sending/)
    expect(said).toMatch(/Check this camera now/)
  })

  it('says nothing when a load can be started', () => {
    expect(cannotStartHere([camera()], 1)).toBeNull()
  })

  it('gives three different answers, not one sentence three times', () => {
    // The point of the whole fix: these are three jobs for three different people, and one
    // sentence is what a mill cannot pick between.
    const said = new Set([
      cannotStartHere([], 1),
      cannotStartHere([camera({ counts_sacks: false })], 1),
      cannotStartHere([camera({ status: 'OFFLINE' })], 1),
    ])
    expect(said.size).toBe(3)
  })

  it('puts the reason on the dashboard row rather than just greying the button', async () => {
    fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [],
      '/api/sessions': sessionsRoute([]),
      '/api/dashboard/today': dashboard({ loads_running: 0 }),
    })
    mount(<Dashboard />)
    expect(
      await screen.findByText(/No camera is attached to this loading point yet/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Start a load' })).toBeDisabled()
    // And on the button itself, so a hover over the thing that will not work answers it.
    expect(screen.getByRole('button', { name: 'Start a load' })).toHaveAttribute(
      'title',
      expect.stringContaining('Add one in Settings'),
    )
  })
})

describe('a backend that is not answering', () => {
  it('produces a sentence a mill can act on, not the browser wording', async () => {
    // `fetch` rejects with "Failed to fetch" in Chromium and something else in Firefox, and
    // every screen rendered that verbatim inside its own sentence.
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )
    await expect(api.areas()).rejects.toThrow(/cannot reach the counting system/)
  })

  it('says counting itself may still be running', async () => {
    // The one non-obvious fact, and the reason it is in the message: the cameras write
    // straight to the database, so an unreachable dashboard has not stopped a single sack
    // being counted. Without it the natural reading of a blank screen mid-load is that the
    // count has been lost — which sends somebody to restart the part that still works.
    expect(NO_RESPONSE_MESSAGE).toMatch(/Counting itself may well be running/)
    expect(NO_RESPONSE_MESSAGE).not.toMatch(/Failed to fetch/)
  })

  it('carries a status no caller can mistake for an HTTP answer', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )
    // Screens branch on `exc.status === 404`. Nothing answered, so there is no status to
    // report and this must not collide with one.
    const caught = await api.areas().catch((exc: unknown) => exc)
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as ApiError).status).toBe(NO_RESPONSE)
  })

  it("keeps the browser's own words as the detail for whoever is debugging it", async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('NetworkError when attempting to fetch resource.')
      }),
    )
    const caught = (await api.areas().catch((exc: unknown) => exc)) as ApiError
    // Not shown to an operator, but it is the only clue to a DNS or TLS fault and an
    // on-call engineer reading a screenshot of the console needs it.
    expect(String((caught.detail as Error).message)).toMatch(/NetworkError/)
  })

  it('reaches the loads screen as words rather than as an empty table', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )
    mount(<Loads />)
    expect(await screen.findByText(/cannot reach the counting system/)).toBeInTheDocument()
    // Never "no loads": that is a statement about the mill's day, and it is not one this
    // screen is in a position to make.
    expect(screen.queryByText(/No loads yet/)).toBeNull()
  })
})

describe('an upload refusal keeps the sentence underneath the headline', () => {
  const file = () => new File([new Uint8Array([1, 2, 3])], 'clip.mp4', { type: 'video/mp4' })

  it('reads a string detail, which used to be discarded for the status line', async () => {
    // The second copy of SAC-81's parse, with the bug still in it. The one refusal on this
    // route that carries a plain string is the one that matters most — a full disk — and it
    // reported itself as "500 Internal Server Error".
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: false,
        status: 500,
        statusText: 'Internal Server Error',
        json: async () => ({
          detail: 'could not store the upload: [Errno 28] No space left on device',
        }),
      })),
    )
    await expect(api.uploadFile(file())).rejects.toThrow(/No space left on device/)
  })

  it('prefers the specific sentence over the headline that fits every failure', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: false,
        status: 422,
        statusText: 'Unprocessable Entity',
        json: async () => ({
          detail: { error: 'the file was refused', detail: 'the video track is 40 hours long' },
        }),
      })),
    )
    await expect(api.uploadFile(file())).rejects.toThrow(/40 hours long/)
  })

  it('still reads the plain error key, which is what this route usually sends', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: false,
        status: 422,
        statusText: 'Unprocessable Entity',
        json: async () => ({ detail: { error: 'File is corrupt or unreadable' } }),
      })),
    )
    await expect(api.uploadFile(file())).rejects.toThrow('File is corrupt or unreadable')
  })

  it('says the same thing as every other call when nothing answers', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch')
      }),
    )
    await expect(api.uploadFile(file())).rejects.toThrow(/cannot reach the counting system/)
  })
})

/**
 * The same defect a third time, and the shape that had never been handled at all.
 *
 * FastAPI answers a bad FIELD with an ARRAY: `{"detail": [{"loc": ["body","kind"], "msg":
 * "Input should be 'RTSP' or 'IPWEBCAM'", …}]}`. In JavaScript `typeof [] === 'object'`, so
 * the array walked straight into the object branch, found no `.detail` and no `.error`, and
 * left the status line standing. Measured against a real refusal from `POST /api/cameras`:
 *
 * | what the operator saw | what the server said |
 * |---|---|
 * | `422 Unprocessable Entity` | `Input should be 'RTSP' or 'IPWEBCAM'` |
 *
 * Every case in this file is one server diagnosis thrown away by the client, and this was
 * the third instance of that in `api/client.ts` alone — the first being SAC-81's `error`
 * before `detail`, the second the copy of it in `uploadFile`. Both call sites now share one
 * `refusalMessage`, so these assertions cover both.
 */
describe('a refused FIELD says which field and what it should be', () => {
  const fastapi = (status: number, detail: unknown) =>
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: false,
        status,
        statusText: 'Unprocessable Entity',
        json: async () => ({ detail }),
      })),
    )

  it('reads the array shape FastAPI validation errors arrive in', () => {
    expect(
      refusalMessage([
        {
          type: 'literal_error',
          loc: ['body', 'kind'],
          msg: "Input should be 'RTSP' or 'IPWEBCAM'",
          input: 'WEBCAM',
        },
      ]),
      // In the words on the screen, not the schema's: the dropdown is labelled
      // "What kind of camera" and there is no field called `kind` anywhere on it.
    ).toBe("What kind of camera: Input should be 'RTSP' or 'IPWEBCAM'")
  })

  it('names every field that was refused, rather than the first one', () => {
    expect(
      refusalMessage([
        { loc: ['body', 'kind'], msg: "Input should be 'RTSP' or 'IPWEBCAM'" },
        { loc: ['body', 'stream_url'], msg: 'String should have at least 1 character' },
      ]),
    ).toBe(
      "What kind of camera: Input should be 'RTSP' or 'IPWEBCAM'; " +
        'Camera address: String should have at least 1 character',
    )
  })

  it('falls back to the status line when the array carries no sentence', () => {
    // An empty or unrecognisable array must not become an empty message: a blank refusal is
    // worse than a status code, because it reads as success.
    expect(refusalMessage([])).toBeNull()
    expect(refusalMessage([{ type: 'literal_error' }])).toBeNull()
  })

  it('names a field nobody has words for by its API name rather than not at all', () => {
    // Honest rather than tidy: an unmapped field keeps `loc`'s own name, because a refusal
    // that drops the field name is the "which input?" defect this branch exists to fix.
    expect(refusalMessage([{ loc: ['body', 'below_floor'], msg: 'Input should be a boolean' }])).toBe(
      'below_floor: Input should be a boolean',
    )
  })

  it('does not put a column name on the screen for a field the screen labels', () => {
    // Measured on the running server: an empty address answered `stream_url: String should
    // have at least 1 character` beside a box labelled "Camera address".
    const said = refusalMessage([
      { loc: ['body', 'stream_url'], msg: 'String should have at least 1 character' },
    ])
    expect(said).toBe('Camera address: String should have at least 1 character')
    expect(said).not.toContain('stream_url')
  })

  it('reaches a caller as the message and not as 422 Unprocessable Entity', async () => {
    fastapi(422, [{ loc: ['body', 'kind'], msg: "Input should be 'RTSP' or 'IPWEBCAM'" }])
    await expect(
      api.createCamera({
        name: 'Phone',
        area_id: 1,
        stream_url: '192.168.1.42:8080',
        is_primary: false,
        // The unknown kind this route refuses. Typed through `as` because the client's own
        // type already forbids it — the refusal being tested is the SERVER's.
        kind: 'WEBCAM' as CameraKind,
      }),
    ).rejects.toThrow(/Input should be 'RTSP' or 'IPWEBCAM'/)
  })

  it('leaves the string and object shapes reading exactly as they did', async () => {
    // The two shapes that already worked must not be traded for the one that did not.
    expect(refusalMessage('area_id does not exist')).toBe('area_id does not exist')
    expect(refusalMessage({ error: 'the stream could not be opened', detail: 'push it here' })).toBe(
      'push it here',
    )
    expect(refusalMessage({ error: 'the stream could not be opened' })).toBe(
      'the stream could not be opened',
    )
    expect(refusalMessage(null)).toBeNull()
  })
})
