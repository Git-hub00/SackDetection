/**
 * The four things a camera can be asked to count, and what they are called on screen.
 *
 * The keys are the API's (`sack`, `human`, `vehicle`, `animal`); the labels are the
 * yard's. "People" rather than "Human" and "Trucks" rather than "Vehicle" because that
 * is what the operator says, and the API's vocabulary is not the operator's.
 *
 * `null` from the API means nobody has chosen and every category is being counted, which
 * is a different thing from `[]` — an operator having chosen to count nothing. The screen
 * has to tell those apart, so the helper below takes `null` and returns all four rather
 * than an empty list.
 */

export type CategoryKey = 'sack' | 'human' | 'vehicle' | 'animal'

export interface CategoryInfo {
  key: CategoryKey
  label: string
  hint: string
  colour: string
}

/** Display order, as the prototype's checkbox grid. */
export const CATEGORIES: CategoryInfo[] = [
  { key: 'sack', label: 'Sacks', hint: 'counted as they go on', colour: 'var(--c2)' },
  { key: 'human', label: 'People', hint: 'each person once', colour: 'var(--c1)' },
  { key: 'vehicle', label: 'Trucks', hint: 'each truck once', colour: 'var(--c4)' },
  { key: 'animal', label: 'Animals', hint: 'each animal once', colour: 'var(--c3)' },
]

export const ALL_KEYS: CategoryKey[] = CATEGORIES.map((c) => c.key)

export const labelOf = (key: string): string =>
  CATEGORIES.find((c) => c.key === key)?.label ?? key

/** What this camera or load is actually counting. `null` = never configured = all four. */
export const watching = (selected: string[] | null): CategoryKey[] =>
  selected === null ? ALL_KEYS : (selected.filter((k) => ALL_KEYS.includes(k as CategoryKey)) as CategoryKey[])

export const watchingWords = (selected: string[] | null): string => {
  const list = watching(selected)
  return list.length ? list.map(labelOf).join(', ') : 'nothing ticked'
}

/**
 * What is being counted on a load that is open, in words.
 *
 * The LOAD's own selection wins over the camera's. They are stored separately on purpose:
 * the camera's column is a standing preference and the load's is what was actually being
 * counted while that truck was filled. Reading the camera's setting to explain a load would
 * be wrong the moment anybody changed it — "why does this load show no people?" is a
 * question about that load, not about today.
 */
export const watchingWordsFor = (
  loadSelection: string[] | null,
  cameraSelection: string[] | null,
): string => watchingWords(loadSelection ?? cameraSelection)
