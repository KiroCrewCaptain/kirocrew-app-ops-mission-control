/**
 * Host names added at App Kit level 1, feature-detected.
 *
 * A named import of an export the host's module does not have fails the whole
 * bundle at link time, so a host older than these seams would show a broken page
 * instead of a slightly plainer one. These names are therefore read off namespace
 * imports, each through an `in` check, and each has a local fallback. Names every
 * supported host has are named-imported where they are used.
 */

import * as sdk from '@kirocrew/app-sdk'
import * as ui from '@kirocrew/app-sdk/ui'
import NativeSelect from './NativeSelect'

/** The host's inline dropdown, or a native `<select>` on a host without one. */
export const Select = ('Select' in ui ? ui.Select : undefined) ?? NativeSelect

/**
 * The host's App Kit seam level, read at each call; 0 on a host whose SDK predates the
 * export. The page reads it to tell a host that edits the autonomy ceiling on the app's
 * own page in Kiro Crew (level 59, `ownerCeilings`) from one where only the file does.
 */
export function hostSdkLevel(): number {
  const level = 'APP_SDK_LEVEL' in sdk ? sdk.APP_SDK_LEVEL : undefined
  return typeof level === 'number' && Number.isFinite(level) ? level : 0
}

/** The App Kit level at which Kiro Crew's app page edits a declared ceiling file. */
export const OWNER_CEILINGS_LEVEL = 59

/** Where the owner edits this app's ceiling in Kiro Crew, from level 59. */
export const OWNER_CEILINGS_PATH = '/apps/detail/ops-mission-control#owner-ceilings'
