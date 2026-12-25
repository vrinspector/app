import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"

import { type ItpItemPublic, ItpsService } from "@/client"
import { MeasuredValue } from "@/components/Itps/ItpLineEvidence"
import { Toaster } from "@/components/ui/sonner"

/*
 * Increment 26 (owner decision B): the line form takes US numbers only, keeps
 * what was typed, and on a blocking line asks for a written exception that
 * the person who took the reading cannot approve.
 */

const ME = "s@example.com"

function line(changes: Partial<ItpItemPublic>): ItpItemPublic {
  return {
    id: 7,
    classification: "hold",
    status: "pending",
    value_type: "number",
    value_unit: "psi",
    value_min: 1200,
    value_max: 1300,
    measured_value: null,
    measured_entry: null,
    measured_unit: null,
    measured_by: null,
    out_of_tolerance: null,
    value_required: false,
    limit_blocking: true,
    exception_current: false,
    exception_reason: null,
    exception_by: null,
    exception_at: null,
    reading_problem: null,
    ...changes,
  } as ItpItemPublic
}

const ok = (data: unknown) => ({ data }) as never

function show(item: ItpItemPublic, canRecord = true) {
  const onSaved = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MeasuredValue
        item={item}
        canRecord={canRecord}
        onSaved={onSaved}
        userEmail={ME}
      />
      <Toaster />
    </QueryClientProvider>,
  )
  return onSaved
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe("the measured value box", () => {
  it.each(["1,5", "12,34"])(
    "refuses %s with an example and sends nothing",
    async (entry) => {
      const update = vi.spyOn(ItpsService, "updateItpItem")
      show(line({}))
      const box = screen.getByTestId("itp-measured-input")
      await userEvent.type(box, `${entry}{Enter}`)
      const problem = await screen.findByTestId("itp-measured-problem")
      expect(problem).toHaveTextContent(`“${entry}”`)
      expect(problem).toHaveTextContent("not guessed")
      expect(problem).toHaveTextContent("1,250.5")
      expect(box).toHaveAttribute("aria-invalid", "true")
      expect(update).not.toHaveBeenCalled()
    },
  )

  it.each(["1,250.5", "1250.5", "1.00"])(
    "sends %s exactly as typed",
    async (entry) => {
      const update = vi
        .spyOn(ItpsService, "updateItpItem")
        .mockResolvedValue(ok(line({})))
      const onSaved = show(line({}))
      await userEvent.type(
        screen.getByTestId("itp-measured-input"),
        `${entry}{Enter}`,
      )
      expect(update).toHaveBeenCalledWith({
        path: { item_id: 7 },
        body: { measured_value: entry },
      })
      expect(screen.queryByTestId("itp-measured-problem")).toBeNull()
      await vi.waitFor(() => expect(onSaved).toHaveBeenCalled())
    },
  )

  it("shows the reading as typed, with its limit and who took it", () => {
    show(
      line({
        measured_value: "1250.50",
        measured_entry: "1,250.50",
        measured_unit: "psi",
        measured_by: "dana@example.com",
        out_of_tolerance: false,
      }),
      false,
    )
    expect(screen.getByTestId("itp-measured-readonly")).toHaveTextContent(
      "1,250.50 psi",
    )
    expect(screen.getByTestId("itp-tolerance")).toHaveTextContent(
      "limit 1,200–1,300 psi",
    )
    expect(screen.getByTestId("itp-measured-by")).toHaveTextContent(
      "Reading by dana@example.com",
    )
  })

  it("marks a required reading", () => {
    show(line({ value_required: true }))
    expect(screen.getByTestId("itp-reading-required")).toBeInTheDocument()
  })
})

describe("the written exception", () => {
  const outOfRange = {
    measured_value: "1150",
    measured_entry: "1,150",
    measured_unit: "psi",
    out_of_tolerance: true,
  }

  it("is approved by someone other than the person who took the reading", async () => {
    const approve = vi
      .spyOn(ItpsService, "approveReadingException")
      .mockResolvedValue(ok(line({})))
    const onSaved = show(
      line({ ...outOfRange, measured_by: "dana@example.com" }),
    )
    expect(screen.getByTestId("itp-out-of-tolerance")).toHaveTextContent(
      "blocks Pass without a written exception",
    )
    await userEvent.click(screen.getByTestId("itp-exception-open"))
    const submit = screen.getByTestId("exception-submit")
    expect(submit).toBeDisabled()
    await userEvent.type(
      screen.getByTestId("exception-reason"),
      "EOR accepts for this test",
    )
    await userEvent.click(submit)
    expect(approve).toHaveBeenCalledWith({
      path: { item_id: 7 },
      body: { reason: "EOR accepts for this test" },
    })
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled())
  })

  it("is not offered to the person who took the reading", () => {
    show(line({ ...outOfRange, measured_by: ME.toUpperCase() }))
    expect(screen.queryByTestId("itp-exception-open")).toBeNull()
    expect(screen.getByTestId("itp-exception-own")).toHaveTextContent(
      "someone else approves",
    )
  })

  it("is shown with who, when and why once approved", () => {
    show(
      line({
        ...outOfRange,
        measured_by: "dana@example.com",
        exception_current: true,
        exception_by: "chris@example.com",
        exception_at: "2026-12-24T09:00:00Z",
        exception_reason: "EOR accepts",
      }),
    )
    expect(screen.getByTestId("itp-exception")).toHaveTextContent(
      "approved by chris@example.com",
    )
    expect(screen.getByTestId("itp-exception")).toHaveTextContent("EOR accepts")
    expect(screen.queryByTestId("itp-exception-open")).toBeNull()
  })

  it("is not asked for on a warning-only line", () => {
    show(
      line({
        ...outOfRange,
        classification: "witness",
        limit_blocking: false,
        measured_by: "dana@example.com",
      }),
    )
    expect(screen.getByTestId("itp-out-of-tolerance")).not.toHaveTextContent(
      "blocks Pass",
    )
    expect(screen.queryByTestId("itp-exception-open")).toBeNull()
  })
})
