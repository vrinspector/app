/**
 * Whose offline copy this is (rebuild increment 30, shared tablets).
 *
 * Signing out clears the device's copy (signout.ts). That can fail — the tab
 * is closed half-way, the browser refuses — and a session can also end
 * without a sign-out (it expires, someone else signs in). So the copy is also
 * tied to the Auth0 `sub` it was made for: before anything is read from it,
 * shown or uploaded, the signed-in person claims it, and a copy that belongs
 * to someone else, or whose clearing did not finish, is cleared first. If
 * clearing fails again, nothing opens: the next person sees nothing of the
 * last person's data, and none of it is sent under their name.
 */

export const OWNER_KEY = "vri.offline.owner"
export const WIPE_KEY = "vri.offline.wipe-pending"

export interface KeyValueStore {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

/** Removes everything this device keeps for offline use. */
export type ClearCopy = () => Promise<void>

function browserStore(): KeyValueStore | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage
  } catch {
    return null
  }
}

/** True when the copy on this device may hold someone else's data. */
export function copyNeedsClearing(sub: string, store: KeyValueStore): boolean {
  if (store.getItem(WIPE_KEY)) return true
  const owner = store.getItem(OWNER_KEY)
  return owner !== null && owner !== sub
}

/** Sign-out: until the clearing has finished, the copy counts as dirty. */
export function markClearing(
  store: KeyValueStore | null = browserStore(),
): void {
  try {
    store?.setItem(WIPE_KEY, new Date().toISOString())
  } catch {
    // Storage refused: the owner check below still applies.
  }
}

export function markCleared(
  store: KeyValueStore | null = browserStore(),
): void {
  try {
    store?.removeItem(WIPE_KEY)
    store?.removeItem(OWNER_KEY)
  } catch {
    // Nothing more to do.
  }
}

/**
 * Makes the copy `sub`'s, clearing it first when it may hold someone else's
 * data. Resolves true when the copy may be used; false (nothing opens) when
 * it could not be cleared or ownership cannot be recorded.
 */
export async function claimCopy(
  sub: string,
  clear: ClearCopy,
  store: KeyValueStore | null = browserStore(),
): Promise<boolean> {
  if (!sub) return false
  if (!store) {
    // No way to tell whose copy it is: start from nothing every time.
    try {
      await clear()
      return true
    } catch {
      return false
    }
  }
  try {
    if (copyNeedsClearing(sub, store)) {
      store.setItem(WIPE_KEY, new Date().toISOString())
      await clear()
      store.removeItem(WIPE_KEY)
    }
    store.setItem(OWNER_KEY, sub)
    return true
  } catch (error) {
    console.warn("Could not clear the last person's offline copy", error)
    return false
  }
}

let claim: { sub: string; done: Promise<boolean> } | null = null

/** One claim per signed-in person per page (the same promise for callers). */
export function claimCopyOnce(
  sub: string,
  clear: ClearCopy,
  store: KeyValueStore | null = browserStore(),
): Promise<boolean> {
  if (!claim || claim.sub !== sub) {
    claim = { sub, done: claimCopy(sub, clear, store) }
  }
  return claim.done
}

/** Tests only. */
export function resetClaim(): void {
  claim = null
}
