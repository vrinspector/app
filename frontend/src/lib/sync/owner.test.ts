import { beforeEach, describe, expect, it, vi } from "vitest"

import {
  claimCopy,
  claimCopyOnce,
  type KeyValueStore,
  markCleared,
  markClearing,
  OWNER_KEY,
  resetClaim,
  WIPE_KEY,
} from "./owner"

function memory(): KeyValueStore & { data: Map<string, string> } {
  const data = new Map<string, string>()
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => {
      data.set(key, value)
    },
    removeItem: (key) => {
      data.delete(key)
    },
  }
}

describe("a shared tablet (increment 30)", () => {
  beforeEach(() => resetClaim())

  it("the first person's copy is theirs; nothing is cleared", async () => {
    const store = memory()
    const clear = vi.fn(async () => {})
    expect(await claimCopy("auth0|a", clear, store)).toBe(true)
    expect(clear).not.toHaveBeenCalled()
    expect(store.data.get(OWNER_KEY)).toBe("auth0|a")
  })

  it("the next person never sees the last person's copy", async () => {
    const store = memory()
    store.setItem(OWNER_KEY, "auth0|a") // sign-out never finished
    const clear = vi.fn(async () => {})
    expect(await claimCopy("auth0|b", clear, store)).toBe(true)
    expect(clear).toHaveBeenCalledOnce()
    expect(store.data.get(OWNER_KEY)).toBe("auth0|b")
  })

  it("a sign-out that did not finish clearing is finished first", async () => {
    const store = memory()
    store.setItem(OWNER_KEY, "auth0|a")
    markClearing(store)
    const clear = vi.fn(async () => {})
    expect(await claimCopy("auth0|a", clear, store)).toBe(true)
    expect(clear).toHaveBeenCalledOnce()
    expect(store.data.has(WIPE_KEY)).toBe(false)
  })

  it("if the copy cannot be cleared, nothing opens", async () => {
    const store = memory()
    store.setItem(OWNER_KEY, "auth0|a")
    const clear = vi.fn(async () => {
      throw new Error("storage refused")
    })
    vi.spyOn(console, "warn").mockImplementation(() => {})
    expect(await claimCopy("auth0|b", clear, store)).toBe(false)
    expect(store.data.get(OWNER_KEY)).toBe("auth0|a")
    expect(store.data.has(WIPE_KEY)).toBe(true) // tried again next time
  })

  it("a finished sign-out leaves no owner and nothing to clear", async () => {
    const store = memory()
    store.setItem(OWNER_KEY, "auth0|a")
    markClearing(store)
    markCleared(store)
    const clear = vi.fn(async () => {})
    expect(await claimCopy("auth0|b", clear, store)).toBe(true)
    expect(clear).not.toHaveBeenCalled()
  })

  it("is claimed once per person per page; a new person claims again", async () => {
    const store = memory()
    const clear = vi.fn(async () => {})
    const first = claimCopyOnce("auth0|a", clear, store)
    expect(claimCopyOnce("auth0|a", clear, store)).toBe(first)
    expect(await first).toBe(true)
    expect(await claimCopyOnce("auth0|b", clear, store)).toBe(true)
    expect(clear).toHaveBeenCalledOnce()
  })
})
