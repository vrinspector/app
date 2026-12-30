import { clearKeptDrawings } from "@/lib/offlineDrawings"
import { photoQueue } from "@/lib/photoQueue"

import { isOfflineSyncEnabled } from "./config"
import { markCleared, markClearing } from "./owner"

/**
 * Removes the offline copy before sign-out: photos kept on the device
 * (increment 20, in every build), drawings kept for viewing offline
 * (increment 21) and the PowerSync copy (when sync is on).
 * A shared tablet must not hand the next person someone else's photos.
 */
export async function clearOfflineCopyBeforeSignOut(): Promise<void> {
  // Increment 30: until every part is cleared the copy counts as dirty, and
  // the next sign-in clears it before anything opens (owner.ts).
  markClearing()
  let cleared = true
  try {
    await photoQueue.clear()
  } catch (error) {
    cleared = false
    console.warn("Could not clear the photos kept on this device", error)
  }
  try {
    await clearKeptDrawings()
  } catch (error) {
    cleared = false
    console.warn("Could not clear the drawings kept on this device", error)
  }
  // The literal env check lets builds without a sync URL drop the import
  // (and PowerSync's SQLite) entirely.
  if (import.meta.env.VITE_POWERSYNC_URL && isOfflineSyncEnabled()) {
    try {
      const { clearOfflineCopy } = await import("./database")
      await clearOfflineCopy()
    } catch (error) {
      cleared = false
      console.warn("Could not clear the offline copy", error)
    }
  }
  if (cleared) markCleared()
}

/**
 * Everything the device keeps for offline use, whether or not this page has
 * opened it (increment 30: a copy left by someone else).
 */
export async function clearEveryOfflineCopy(): Promise<void> {
  await photoQueue.clear()
  await clearKeptDrawings()
  if (import.meta.env.VITE_POWERSYNC_URL && isOfflineSyncEnabled()) {
    const { wipeOfflineDatabase } = await import("./database")
    await wipeOfflineDatabase()
  }
}
