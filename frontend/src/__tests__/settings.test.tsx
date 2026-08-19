/**
 * Settings.
 *
 * Two things are being pinned: that the screen is the five cards the product owner approved
 * and not the six it used to be, and that every control on it writes to the server and then
 * shows what the server stored. A setting that flips locally and fails quietly is worse than
 * one that refuses, because the operator walks away believing it.
 */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Settings } from '../pages/Settings'
import { area, camera, fakeApi, Hang, mount, Refuse, site, type FakeApi } from './harness'

let api: FakeApi

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
})

describe('what the screen is made of', () => {
  it('is the five cards, in order', async () => {
    api = fakeApi()
    const { view } = mount(<Settings />)
    await screen.findByText('Loading points')
    const titles = [...view.container.querySelectorAll('.card-title')].map((t) => t.textContent)
    expect(titles).toEqual([
      'Loading points',
      'How loads start',
      'What each camera counts',
      'How long to keep recordings',
      'Where the count is cross-checked',
    ])
  })

  it('has no Mill card and nothing about people or users', async () => {
    api = fakeApi()
    const { view } = mount(<Settings />)
    await screen.findByText('Loading points')
    const titles = [...view.container.querySelectorAll('.card-title')].map((t) =>
      (t.textContent ?? '').toLowerCase(),
    )
    // The mill's name is edited from the circle in the top bar; a card for it here was a
    // second place to do the same thing. Nobody manages users in this product at all.
    for (const gone of ['mill', 'people', 'user', 'account', 'shift'])
      expect(titles.some((title) => title.includes(gone))).toBe(false)
    // …and none of the banned vocabulary anywhere on the screen.
    const words = (view.container.textContent ?? '').toLowerCase()
    for (const banned of ['model', 'accuracy', 'calibrat', 'bring-up'])
      expect(words).not.toContain(banned)
  })
})

/**
 * A broken API must not read as an empty mill.
 *
 * "No loading points yet. Add one to attach a camera." is a statement about the yard. Shown
 * when the read failed, it tells an operator their configuration is gone and invites them to
 * recreate it — which produces duplicate points and cameras the moment the API recovers.
 */
describe('when the settings cannot be read', () => {
  it('quotes the server instead of saying there are no loading points', async () => {
    api = fakeApi({ '/api/areas': new Refuse(500, 'the database is not answering') })
    mount(<Settings />)
    // Said in both cards that list them, because both would otherwise claim the same thing.
    expect(
      await screen.findAllByText(
        'The loading points could not be read: the database is not answering',
      ),
    ).toHaveLength(2)
    expect(screen.queryByText(/No loading points yet/)).toBeNull()
  })

  it('quotes the server instead of saying there are no cameras', async () => {
    api = fakeApi({ '/api/cameras': new Refuse(503, 'the API is restarting') })
    mount(<Settings />)
    expect(
      await screen.findByText('The cameras could not be read: the API is restarting'),
    ).toBeInTheDocument()
    expect(screen.queryByText('No cameras yet.')).toBeNull()
  })

  it('says it is still reading rather than guessing, while the request hangs', async () => {
    api = fakeApi({ '/api/areas': new Hang(), '/api/cameras': new Hang() })
    mount(<Settings />)
    // A hang is not an empty mill either: for as long as it lasts the screen knows nothing.
    expect(await screen.findAllByText('Reading the loading points…')).toHaveLength(2)
    expect(screen.getByText('Reading the cameras…')).toBeInTheDocument()
    expect(screen.queryByText(/No loading points yet/)).toBeNull()
    expect(screen.queryByText('No cameras yet.')).toBeNull()
  })

  it('still says the mill is empty when it really is', async () => {
    api = fakeApi({ '/api/areas': [], '/api/cameras': [] })
    mount(<Settings />)
    // The sentence is not gone — it is only shown when the emptiness was actually read.
    expect(await screen.findByText('No loading points yet. Add one to attach a camera.')).toBeInTheDocument()
    expect(screen.getByText('No cameras yet.')).toBeInTheDocument()
  })
})

describe('loading points', () => {
  it('lists each point with the yard’s note and its cameras', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard', note: null })],
      '/api/cameras': [camera(), camera({ id: 2, name: 'Main gate — wide' })],
    })
    mount(<Settings />)
    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    const row = within(card).getByText('Main gate').closest('.row') as HTMLElement
    expect(within(row).getByText('Front weighbridge side')).toBeInTheDocument()
    expect(within(row).getByText('Main gate — loading side, Main gate — wide')).toBeInTheDocument()
    expect(within(row).getByText('2 cameras')).toBeInTheDocument()

    const bare = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    // No note written means no note shown, not an invented description.
    expect(within(bare).getByText('no camera yet')).toBeInTheDocument()
    expect(within(bare).getByText('0 cameras')).toBeInTheDocument()
  })

  it('adds a point and shows it in the list', async () => {
    let areas = [area()]
    api = fakeApi({
      '/api/areas': () => areas,
      'POST /api/areas': (body: { name: string; note?: string }) => {
        const created = area({ id: 5, name: body.name, note: body.note ?? null })
        areas = [...areas, created]
        return created
      },
    })
    mount(<Settings />)
    await userEvent.click(await screen.findByRole('button', { name: '+ Add' }))
    await userEvent.type(screen.getByLabelText('Name it the way the yard calls it'), 'Godown 3 dock')
    await userEvent.type(screen.getByLabelText('A short note (optional)'), 'next to the boiler')
    await userEvent.click(screen.getByRole('button', { name: 'Add loading point' }))

    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    await waitFor(() => expect(within(card).getByText('Godown 3 dock')).toBeInTheDocument())
    expect(within(card).getByText('next to the boiler')).toBeInTheDocument()
    expect(api.bodyOf('POST /api/areas')).toEqual({ name: 'Godown 3 dock', note: 'next to the boiler' })
  })

  it('removes a point and says so', async () => {
    let areas = [area(), area({ id: 2, name: 'Rear yard' })]
    api = fakeApi({
      '/api/areas': () => areas,
      'DELETE /api/areas/2': () => {
        areas = [areas[0]]
        return {}
      },
    })
    mount(<Settings />)
    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    const row = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    await userEvent.click(within(row).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(within(card).queryByText('Rear yard')).toBeNull())
    expect(screen.getByRole('status')).toHaveTextContent('Rear yard removed')
  })

  /**
   * The server refuses a removal that would cost something, and names what. Those sentences
   * are the whole value of the refusal — "move the camera" and "12 loads would have nowhere
   * to say they happened" call for different actions — so they are quoted, not paraphrased.
   */
  it('quotes the server when a camera is still on the loading point', async () => {
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      'DELETE /api/areas/2': new Refuse(
        409,
        'Rear yard still has 1 camera on it (Dock cam). Move or remove them first.',
      ),
    })
    mount(<Settings />)
    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    const row = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    await userEvent.click(within(row).getByRole('button', { name: 'Remove' }))

    await waitFor(() =>
      expect(
        screen.getByText(
          'Rear yard still has 1 camera on it (Dock cam). Move or remove them first.',
        ),
      ).toBeInTheDocument(),
    )
    // What became of the point, said separately from the reason.
    expect(screen.getByText('Rear yard was kept')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Rear yard could not be removed')
    // Still listed, because it is still there. A row that vanished on a refusal would come
    // back on the next read and look like a bug in the removal.
    expect(within(card).getByText('Rear yard')).toBeInTheDocument()
  })

  it('quotes the server when loads are recorded against the loading point', async () => {
    const said =
      'Rear yard has 12 loads recorded against it. Deleting it would leave those loads with nowhere to say they happened, so it is kept.'
    api = fakeApi({
      '/api/areas': [area(), area({ id: 2, name: 'Rear yard' })],
      'DELETE /api/areas/2': new Refuse(409, said),
    })
    mount(<Settings />)
    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    const row = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    await userEvent.click(within(row).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(screen.getByText(said)).toBeInTheDocument())
    expect(within(card).getByText('Rear yard')).toBeInTheDocument()
  })

  it('treats a point that is already gone as gone, not as a failure', async () => {
    let points = [area(), area({ id: 2, name: 'Rear yard' })]
    api = fakeApi({
      '/api/areas': () => points,
      'DELETE /api/areas/2': () => {
        points = [points[0]]
        return new Refuse(404, 'loading point not found')
      },
    })
    mount(<Settings />)
    const card = (await screen.findByText('Loading points')).closest('.card') as HTMLElement
    const row = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    await userEvent.click(within(row).getByRole('button', { name: 'Remove' }))
    // Somebody else removed it. Reporting a failure about a point that is not there would be
    // a message the operator cannot act on and does not need.
    await waitFor(() => expect(within(card).queryByText('Rear yard')).toBeNull())
    expect(screen.getByRole('status')).toHaveTextContent('Rear yard was already removed')
    expect(screen.queryByText(/was kept/)).toBeNull()
  })})

describe('how loads start', () => {
  it('shows what is stored and writes the change', async () => {
    let stored = site({ auto_start_loads: false })
    api = fakeApi({
      '/api/site': () => stored,
      'PUT /api/site': (body: Record<string, unknown>) => {
        stored = { ...stored, ...body }
        return stored
      },
    })
    mount(<Settings />)
    const toggle = await screen.findByRole('checkbox')
    expect(toggle).not.toBeChecked()
    await userEvent.click(toggle)
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeChecked())
    expect(stored.auto_start_loads).toBe(true)
    expect(screen.getByRole('status')).toHaveTextContent('Loads will start on their own')
  })

  it('says the setting could not be read rather than showing a default', async () => {
    api = fakeApi({ '/api/site': new Refuse(503, 'the settings row is missing') })
    mount(<Settings />)
    // A switch shown in a position nobody chose is a lie about what the system will do.
    // Both settings that come from that row say so, rather than either showing a default.
    expect((await screen.findAllByText(/This setting could not be read/)).length).toBe(2)
    expect(screen.queryByRole('checkbox')).toBeNull()
  })
})

describe('what each camera counts', () => {
  it('turns a category off on that camera and shows the stored result', async () => {
    let cams = [camera({ detect_categories: ['sack', 'human'] })]
    api = fakeApi({
      '/api/cameras': () => cams,
      'PUT /api/cameras/1': (body: { detect_categories: string[] }) => {
        cams = [{ ...cams[0], detect_categories: body.detect_categories }]
        return cams[0]
      },
    })
    mount(<Settings />)
    const card = (await screen.findByText('What each camera counts')).closest('.card') as HTMLElement
    const people = within(card).getByRole('button', { name: 'People' })
    expect(people).toHaveClass('pill--live')
    await userEvent.click(people)
    await waitFor(() =>
      expect(within(card).getByRole('button', { name: 'People' })).toHaveClass('pill--off'),
    )
    expect(cams[0].detect_categories).toEqual(['sack'])
    expect(screen.getByRole('status')).toHaveTextContent(
      'People will not be counted on Main gate — loading side',
    )
  })

  it('warns when a camera has nothing ticked', async () => {
    api = fakeApi({ '/api/cameras': [camera({ detect_categories: [] })] })
    mount(<Settings />)
    expect(
      await screen.findByText('nothing ticked — no load can start on this camera'),
    ).toBeInTheDocument()
  })

  it('says a change could not be saved rather than leaving the pill flipped', async () => {
    api = fakeApi({
      '/api/cameras': [camera({ detect_categories: ['sack'] })],
      'PUT /api/cameras/1': new Refuse(500, 'the camera row is locked'),
    })
    mount(<Settings />)
    const card = (await screen.findByText('What each camera counts')).closest('.card') as HTMLElement
    await userEvent.click(within(card).getByRole('button', { name: 'Animals' }))
    // The action and the server's own reason, as two parts of one line — and the same
    // sentence in the toast, which is what somebody watching the pill will see move.
    await waitFor(() => expect(screen.getByText('the camera row is locked')).toBeInTheDocument())
    expect(
      screen.getAllByText('Animals could not be changed on Main gate — loading side'),
    ).toHaveLength(2)
    expect(within(card).getByRole('button', { name: 'Animals' })).toHaveClass('pill--off')
  })
})

describe('how long recordings are kept', () => {
  it('offers the stored value as selected, and writes a change', async () => {
    let stored = site({ clip_retention_days: 14 })
    api = fakeApi({
      '/api/site': () => stored,
      'PUT /api/site': (body: Record<string, unknown>) => {
        stored = { ...stored, ...body }
        return stored
      },
    })
    mount(<Settings />)
    const select = (await screen.findByLabelText("Keep each load's video for")) as HTMLSelectElement
    expect(select).toHaveValue('14')
    await userEvent.selectOptions(select, '60')
    await waitFor(() => expect(stored.clip_retention_days).toBe(60))
    expect(screen.getByRole('status')).toHaveTextContent('Recordings kept for 60 days')
    expect(screen.getByText('Counts are kept for good — this is only about the video.')).toBeInTheDocument()
  })

  it('keeps a value set elsewhere selectable', async () => {
    api = fakeApi({ '/api/site': site({ clip_retention_days: 45 }) })
    mount(<Settings />)
    const select = (await screen.findByLabelText("Keep each load's video for")) as HTMLSelectElement
    // Otherwise opening this screen would silently offer to change a stored setting.
    expect(select).toHaveValue('45')
    expect(within(select).getByText('45 days')).toBeInTheDocument()
  })
})

describe('where the count is cross-checked', () => {
  it('says which points have a second opinion and which do not', async () => {
    api = fakeApi({
      '/api/areas': [
        area({ id: 1, name: 'Main gate' }),
        area({ id: 2, name: 'Godown 2 dock' }),
        area({ id: 3, name: 'Rear yard' }),
      ],
      '/api/cameras': [
        camera({ id: 1, area_id: 1, name: 'Main gate — loading side' }),
        camera({ id: 2, area_id: 1, name: 'Main gate — wide' }),
        camera({ id: 3, area_id: 2, name: 'Godown 2 — dock side' }),
        camera({ id: 4, area_id: 3, name: 'Rear yard camera', counts_sacks: false }),
      ],
    })
    mount(<Settings />)
    const card = (await screen.findByText('Where the count is cross-checked')).closest(
      '.card',
    ) as HTMLElement

    const two = within(card).getByText('Main gate').closest('.row') as HTMLElement
    expect(two).not.toBeNull()
    expect(within(two).getByText('2 cameras')).toBeInTheDocument()
    expect(
      within(two).getByText(
        'Both count the same truck; the higher figure is the load, the gap is shown.',
      ),
    ).toBeInTheDocument()

    const one = within(card).getByText('Godown 2 dock').closest('.row') as HTMLElement
    expect(within(one).getByText('one camera')).toBeInTheDocument()
    expect(
      within(one).getByText('A missed sack here would go unnoticed. A second camera would catch it.'),
    ).toBeInTheDocument()

    const none = within(card).getByText('Rear yard').closest('.row') as HTMLElement
    expect(within(none).getByText('nothing counting')).toBeInTheDocument()
    expect(within(none).getByText('A load started here would count nothing.')).toBeInTheDocument()
  })

  it('does not count a camera whose Sacks tick is off as a counting camera', async () => {
    api = fakeApi({
      '/api/areas': [area()],
      '/api/cameras': [
        camera({ id: 1, detect_categories: ['sack'] }),
        // Flagged as counting here, but not looking for sacks: it counts nothing, and
        // presenting it as a cross-check would explain a load of zero as a mystery.
        camera({ id: 2, name: 'Main gate — wide', detect_categories: ['human'] }),
      ],
    })
    mount(<Settings />)
    const card = (await screen.findByText('Where the count is cross-checked')).closest(
      '.card',
    ) as HTMLElement
    expect(within(card).getByText('one camera')).toBeInTheDocument()
  })
})
