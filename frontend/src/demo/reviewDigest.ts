/*
 * Demo build only: a stand-in for the server's review digest (increment 24).
 * The real API hashes a canonical JSON snapshot with SHA-256; the demo only
 * needs "same content, same string", so a short FNV-1a hash of the JSON will
 * do.
 */
export function demoDigest(value: unknown): string {
  const text = JSON.stringify(value)
  let hash = 0x811c9dc5
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193) >>> 0
  }
  return hash.toString(16).padStart(8, "0")
}
