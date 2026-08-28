// The 7 fluids the agent actually has (one dedicated pump per tank).
// Single source of truth — importing this everywhere is what stops pages
// drifting out of sync with the hardware the way the old hardcoded
// ['N','P','K'] lists did.

export const MACROS = ['N', 'P', 'K', 'S']       // canopy-scaled doses
export const MICROS = ['Mg', 'Mn', 'Fe', 'Zn', 'Ca']    // fixed small doses (trace)
export const NUTRIENTS = [...MACROS, ...MICROS]
export const FLUIDS = ['water', ...NUTRIENTS]

// Display order for tank bars: water first, then macros, then micros.
export function orderTanks(tanks) {
  return Object.keys(tanks || {}).sort((a, b) => {
    const ia = FLUIDS.indexOf(a)
    const ib = FLUIDS.indexOf(b)
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib)
  })
}
