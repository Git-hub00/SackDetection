/**
 * The arithmetic and the wording, tested where they are decided.
 *
 * These are pure functions, and they are the ones every screen goes through: if two screens
 * ever disagree about a load's count, or about whether a figure exists, it will be because
 * one of them stopped coming through here.
 */

import { describe, expect, it } from 'vitest'
import {
  addMins,
  dayIndex,
  dayLabel,
  dur,
  figure,
  hhmm,
  isoDayShort,
  loadCount,
  loadMinutes,
  loadName,
  loadRef,
  minutesSince,
  nfmt,
  plural,
  startedBy,
} from '../format'
import { initialsOf } from '../site/SiteProvider'
import { versusUsual } from '../components/TodayHere'
import { attachedTallies, countingCams, liveCam, mainCam, pointName, runningAt } from '../yard'
import type { SessionDetail, SessionSummary } from '../api/client'
import { area, at, camera, detail, load, tally } from './harness'

/**
 * `final_count` is what the server resolves, and every fixture in this suite derives it — which
 * is right, because that is what a real payload does. It also means the three fallback branches
 * below were never being reached: three tests naming three rules were all returning at the
 * first, and deleting the correction branch left the whole suite green.
 *
 * These build the case the fallback exists for: a response that predates the field.
 */
const withoutFinalCount = <T extends SessionSummary>(row: T): T => {
  const copy = { ...row }
  delete (copy as { final_count?: number }).final_count
  return copy
}

describe('the count of a load whose payload has no resolved figure', () => {
  it('is the correction, whatever the cameras said', () => {
    const row = withoutFinalCount(
      detail({
        corrected_net: 414,
        net_count: 404,
        consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
      }),
    )
    expect(row.final_count).toBeUndefined()
    expect(loadCount(row)).toBe(414)
  })

  it('is the cross-check when two cameras counted and nothing was corrected', () => {
    const row = withoutFinalCount(
      detail({
        corrected_net: null,
        net_count: 813,
        consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
      }),
    )
    // 813 is both cameras' events added together. It is not a number about this truck.
    expect(loadCount(row)).toBe(409)
  })

  it('is the session net when one camera counted and nothing was corrected', () => {
    const row = withoutFinalCount(detail({ corrected_net: null, net_count: 412, consolidated: null }))
    expect(loadCount(row)).toBe(412)
  })

  it('falls back on a list row too, which carries no camera figures at all', () => {
    expect(loadCount(withoutFinalCount(load({ corrected_net: 414, net_count: 412 })))).toBe(414)
    expect(loadCount(withoutFinalCount(load({ net_count: 412 })))).toBe(412)
  })
})

describe("a load's count", () => {
  it('is the figure the server resolved, not one re-derived here', () => {
    // A two-camera load's session net counts both cameras' events, so re-deriving from
    // `net_count` here would show nearly double the truck's real count on any screen that
    // only had a list row.
    expect(loadCount({ ...load({ net_count: 813 }), final_count: 409 })).toBe(409)
  })

  it('is the correction when there is one, whatever the cameras said', () => {
    // A correction outranks everything: the whole point of one is to end a doubt, not move it.
    expect(
      loadCount(
        detail({
          corrected_net: 414,
          net_count: 404,
          consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
        }),
      ),
    ).toBe(414)
  })

  it('is the server’s consolidated figure when two cameras counted', () => {
    expect(
      loadCount(
        detail({
          net_count: 404,
          consolidated: { count: 409, gap: 5, agree: false, note: '5 apart.' },
        }),
      ),
    ).toBe(409)
  })

  it('is the load’s own net when no camera figures exist', () => {
    // Every load taken before per-camera counting existed. Absence of rows must read as "no
    // per-camera evidence", never as a load that counted nothing.
    expect(loadCount(detail({ net_count: 412, consolidated: null, per_camera: [] }))).toBe(412)
    expect(loadCount(load({ net_count: 412 }))).toBe(412)
  })
})

describe('a figure that does not exist', () => {
  it('renders as words, not as zero', () => {
    expect(figure(null, 'not counted yet')).toBe('not counted yet')
    expect(figure(undefined, 'none yet')).toBe('none yet')
    // …and a real zero still renders as zero: it is a measurement.
    expect(figure(0, 'not counted yet')).toBe('0')
  })

  it('leaves an open load without a duration rather than calling it zero', () => {
    expect(loadMinutes(load({ duration_s: null }))).toBeNull()
    expect(loadMinutes(load({ duration_s: 2280 }))).toBe(38)
    // A load that lasted under a minute still took some time.
    expect(loadMinutes(load({ duration_s: 20 }))).toBe(1)
  })

  it('counts an open load’s minutes from when it started, and never as zero', () => {
    expect(minutesSince(at('06:00'), new Date(at('06:38')).getTime())).toBe(38)
    expect(minutesSince(at('06:00'), new Date(at('06:00')).getTime())).toBe(1)
  })
})

describe('the words for a time', () => {
  it('names today, yesterday and further back', () => {
    expect(dayLabel(0)).toBe('Today')
    expect(dayLabel(1)).toBe('Yesterday')
    expect(dayLabel(4)).toBe('4 days ago')
  })

  it('reads a day off a timestamp in the mill’s own timezone', () => {
    expect(dayIndex(at('06:12', 0))).toBe(0)
    expect(dayIndex(at('23:50', 1))).toBe(1)
    expect(dayIndex(at('00:10', 3))).toBe(3)
  })

  it('writes a duration the way it would be said', () => {
    expect(dur(38)).toBe('38 min')
    expect(dur(60)).toBe('1 hr 0 min')
    expect(dur(95)).toBe('1 hr 35 min')
  })

  it('takes the clock time from the timestamp, and adds to it', () => {
    expect(hhmm(at('06:12'))).toBe('06:12')
    expect(hhmm(null)).toBe('—')
    expect(addMins(at('06:12'), 38)).toBe('06:50')
    expect(addMins(at('23:50'), 20)).toBe('00:10')
  })

  it('renders a day from the week array', () => {
    expect(isoDayShort('2026-08-19')).toBe('19 Aug')
  })
})

describe('how a load is referred to', () => {
  it('is where and when, with a short reference', () => {
    expect(loadRef(1042)).toBe('L-1042')
    expect(loadName('Main gate', at('06:12'))).toBe('Main gate · 06:12')
  })

  it('says how it started in words rather than a code', () => {
    expect(startedBy('AUTO')).toBe('Automatic')
    expect(startedBy('MANUAL')).toBe('Started by hand')
  })

  it('groups digits the way the mill reads them', () => {
    expect(nfmt(1226)).toBe('1,226')
    expect(nfmt(123456)).toBe('1,23,456')
  })

  it('makes one load singular', () => {
    expect(plural(1, 'load')).toBe('1 load')
    expect(plural(3, 'load')).toBe('3 loads')
    expect(plural(1, 'camera')).toBe('1 camera')
  })
})

describe('the mill and its cameras', () => {
  const cams = [
    camera({ id: 1, area_id: 1, counts_sacks: true }),
    camera({ id: 2, area_id: 1, counts_sacks: true, name: 'Main gate — wide', is_primary: false }),
    camera({ id: 3, area_id: 1, counts_sacks: false, name: 'Main gate — gate', is_primary: false }),
    camera({ id: 4, area_id: 2, counts_sacks: true, name: 'Rear yard', status: 'OFFLINE' }),
  ]

  it('counts every camera counting sacks at a point, not just one', () => {
    // More than one is the cross-check, so this is a list.
    expect(countingCams(cams, 1).map((c) => c.id)).toEqual([1, 2])
    expect(countingCams(cams, 2).map((c) => c.id)).toEqual([4])
  })

  it('picks the picture for a point, and only a reachable one to watch', () => {
    expect(mainCam(cams, 1)?.id).toBe(1)
    expect(liveCam(cams, 1)?.id).toBe(1)
    // The only camera at point 2 is offline: there is nothing to watch, and that must be
    // undefined rather than a camera that cannot send a picture.
    expect(liveCam(cams, 2)).toBeUndefined()
  })

  it('names a point, and says so when there is not one', () => {
    expect(pointName([area({ id: 1, name: 'Main gate' })], 1)).toBe('Main gate')
    expect(pointName([], 1)).toBe('—')
    expect(pointName([area()], null)).toBe('—')
  })

  it('finds the load open at a point', () => {
    const open = [load({ id: 1043, area_id: 2, status: 'ACTIVE' })]
    expect(runningAt(open, 2)?.id).toBe(1043)
    expect(runningAt(open, 1)).toBeUndefined()
  })

  it('lists every counting camera on a load, the ones that counted nothing at zero', () => {
    // The real camera counted 6; the phone (id 2, same point, also counting) counted nothing,
    // so the server left it out of `per_camera`. It belongs on the finished load, at zero.
    const detail = {
      area_id: 1,
      per_camera: [tally({ camera_id: 1, camera_name: 'Main gate — loading side', net_count: 6 })],
    } as SessionDetail
    const rows = attachedTallies(detail, cams)
    expect(rows.map((r) => [r.camera_id, r.net_count])).toEqual([
      [1, 6], // the one that counted, first and untouched
      [2, 0], // the counting phone that saw nothing — restored, at zero
    ])
    // camera 3 does not count sacks here, and camera 4 is at a different point: neither is
    // "attached to this load", so neither is invented onto it.
    expect(rows.map((r) => r.camera_id)).not.toContain(3)
    expect(rows.map((r) => r.camera_id)).not.toContain(4)
  })

  it('keeps a camera that counted even if it no longer counts here, and never invents on an upload', () => {
    // A camera that committed a count but has since had "counts sacks" turned off must not be
    // dropped — the count it made is real. And an upload (no loading point) gets no cameras
    // invented onto it.
    const withRetired = {
      area_id: 1,
      per_camera: [tally({ camera_id: 3, camera_name: 'Main gate — gate', net_count: 4 })],
    } as SessionDetail
    expect(attachedTallies(withRetired, cams).map((r) => r.camera_id)).toEqual([3, 1, 2])

    const upload = { area_id: null, per_camera: [] } as unknown as SessionDetail
    expect(attachedTallies(upload, cams)).toEqual([])
  })

  it('invents nothing onto a load that has no per-camera evidence at all', () => {
    // An empty `per_camera` on a real load is not "the cameras were silent" — it is a load
    // counted before per-camera tallies existed (or a catch-up replay with no camera on its
    // events), whose figure comes from the session total. Injecting the area's cameras at 0
    // there would print "counted nothing" against every camera beside a real count — a
    // confident zero standing in for the unknown. It is left exactly as the server sent it.
    const unattributed = { area_id: 1, per_camera: [] } as unknown as SessionDetail
    expect(attachedTallies(unattributed, cams)).toEqual([])
  })
})

describe('today against an ordinary day', () => {
  const week = (...sacks: number[]) =>
    sacks.map((n, i) => ({ day: `2026-08-1${i}`, sacks: n }))

  it('compares today with the average of the earlier days that had loads', () => {
    // Days with nothing loaded are left out: a point used twice a week would otherwise look
    // as though every day were a bad one.
    expect(versusUsual(week(300, 0, 200, 0, 0, 500), 500)).toBe(
      '250 more than an ordinary day here (250)',
    )
    expect(versusUsual(week(400, 400, 400, 400, 400, 100), 100)).toBe(
      '300 short of an ordinary day here (400)',
    )
  })

  it('says there is nothing to compare with rather than dividing by nothing', () => {
    expect(versusUsual(week(0, 0, 0, 0, 0, 120), 120)).toBe(
      'no earlier days at this point to compare with',
    )
  })
})

describe('the initials in the circle', () => {
  it('takes two letters off the name', () => {
    expect(initialsOf('Sri Lakshmi Rice Mill')).toBe('SL')
    expect(initialsOf('anjaneya')).toBe('A')
  })

  it('says nothing rather than something wrong when there is no name', () => {
    expect(initialsOf('')).toBe('—')
    expect(initialsOf(null)).toBe('—')
    expect(initialsOf('123')).toBe('—')
  })
})
