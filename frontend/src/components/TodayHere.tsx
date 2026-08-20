/**
 * Today, at one loading point — the question somebody standing at a camera asks next.
 *
 * Two of these figures are deliberately different numbers: the sacks include the truck
 * being loaded right now, because they are already on it, while "trucks finished" does not,
 * because it has not finished. A mill owner adding them up by hand would get the same
 * answer, which is the only test that matters for a pair like this.
 *
 * The comparison line ("240 more than an ordinary day here") is the point of the card. A
 * figure on its own cannot be judged by somebody who has not been keeping the average in
 * their head all week.
 */

import type { AreaToday } from '../api/client'
import { BarChart } from './BarChart'
import { dayShort, dur, figure, isoDayShort, nfmt, plural } from '../format'
import { Card, CardBody, CardHead, Stat } from './ui'

/** How today compares with an ordinary day at this point. Days with nothing loaded are
 *  left out of the average: a point that is used twice a week would otherwise look as
 *  though every day were a bad one. */
export function versusUsual(week: { day: string; sacks: number }[], today: number): string {
  const earlier = week.slice(0, -1).filter((entry) => entry.sacks > 0)
  if (earlier.length === 0) return 'no earlier days at this point to compare with'
  const usual = Math.round(earlier.reduce((total, entry) => total + entry.sacks, 0) / earlier.length)
  return today >= usual
    ? `${nfmt(today - usual)} more than an ordinary day here (${nfmt(usual)})`
    : `${nfmt(usual - today)} short of an ordinary day here (${nfmt(usual)})`
}

export function TodayHere({
  pointName,
  today,
  error,
  loading,
  /** True while a load is open here. It changes what three of the notes say. */
  running,
}: {
  pointName: string
  today: AreaToday | null
  error: string | null
  loading: boolean
  running: boolean
}) {
  return (
    <Card>
      <CardHead title={`Today at ${pointName}`} right={<span className="sub">{dayShort(0)}</span>} />
      <CardBody>
        {today === null ? (
          <p className="sub" style={{ margin: 0 }}>
            {error ? `Today's figures could not be read: ${error}` : loading ? 'Reading today…' : ''}
          </p>
        ) : (
          <>
            <div className="grid g4">
              <Stat
                label="Sacks today"
                size="md"
                value={figure(today.sacks_today, 'not counted yet')}
                note={running ? 'including the truck being loaded now' : 'all loads finished'}
              />
              <Stat
                label="Trucks finished"
                size="md"
                value={figure(today.loads_finished, 'none yet')}
                note={running ? '1 more being loaded now' : 'none loading now'}
              />
              {/* An average needs something finished to be an average of. Nothing finished
                  is not an average of zero — it is no average at all, and the note says so
                  rather than the figure claiming a number. */}
              <Stat
                label="Average a truck"
                size="md"
                value={today.avg_per_load === null ? '—' : nfmt(today.avg_per_load)}
                note={
                  today.loads_finished
                    ? `over ${plural(today.loads_finished, 'load')}`
                    : 'nothing finished yet'
                }
              />
              <Stat
                label="Time on the trucks"
                size="md"
                value={today.minutes_total ? dur(today.minutes_total) : '—'}
                note={
                  today.loads_finished
                    ? `about ${Math.round(today.minutes_total / today.loads_finished)} min each`
                    : 'nothing finished yet'
                }
              />
            </div>
            <div
              style={{
                marginTop: 'var(--s4)',
                borderTop: '1px solid var(--border)',
                paddingTop: 'var(--s4)',
              }}
            >
              <div className="legend">
                <span>
                  <b>{versusUsual(today.week, today.sacks_today)}</b>
                </span>
              </div>
              <div style={{ marginTop: 'var(--s3)' }}>
                <BarChart
                  height={74}
                  few
                  bars={today.week.map((entry, i) => ({
                    value: entry.sacks,
                    label: i === today.week.length - 1 ? 'Today' : isoDayShort(entry.day),
                    highlight: i === today.week.length - 1,
                  }))}
                />
              </div>
              <div
                className="legend"
                style={{ marginTop: 'var(--s2)', justifyContent: 'space-between', maxWidth: 440 }}
              >
                <span>{today.week.length ? isoDayShort(today.week[0].day) : ''}</span>
                <span>Today</span>
              </div>
            </div>
          </>
        )}
      </CardBody>
    </Card>
  )
}
