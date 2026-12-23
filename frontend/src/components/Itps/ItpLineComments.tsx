import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { MessageSquarePlus } from "lucide-react"
import { useState } from "react"

import { type ItpItemCommentPublic, ItpsService } from "@/client"
import { Button } from "@/components/ui/button"
import { LoadingButton } from "@/components/ui/loading-button"
import { Textarea } from "@/components/ui/textarea"
import useCustomToast from "@/hooks/useCustomToast"
import { formatDateTime } from "@/lib/format"
import { itpCommentsQuery, itpKeys } from "@/lib/queries"
import { extractErrorMessage } from "@/utils"

/**
 * Increment 25 (owner decision C): once a line is signed its note is locked,
 * so anything said about it afterwards goes in this dated log — who, when,
 * in order. Comments are only ever added. One request per ITP screen
 * (`GET /itps/{id}/comments`), shared by every line.
 */
export function ItpLineComments({
  itpId,
  itemId,
  canComment,
}: {
  itpId: number
  itemId: number
  canComment: boolean
}) {
  const queryClient = useQueryClient()
  const { showErrorToast, showSuccessToast } = useCustomToast()
  const [open, setOpen] = useState(false)
  const [body, setBody] = useState("")
  const query = useQuery(itpCommentsQuery(itpId))
  const comments = (query.data ?? []).filter((c) => c.itp_item_id === itemId)

  const add = useMutation({
    mutationFn: async () =>
      (
        await ItpsService.addItemComment({
          path: { item_id: itemId },
          body: { body: body.trim() },
        })
      ).data as ItpItemCommentPublic,
    onSuccess: () => {
      showSuccessToast("Comment added")
      setBody("")
      setOpen(false)
      queryClient.invalidateQueries({ queryKey: itpKeys.comments(itpId) })
    },
    onError: (error: Error) => showErrorToast(extractErrorMessage(error)),
  })

  if (!comments.length && !canComment) return null

  return (
    <div className="flex flex-col gap-2" data-testid="itp-line-comments">
      {comments.length ? (
        <ol className="flex flex-col gap-1.5 text-sm">
          {comments.map((comment) => (
            <li
              key={comment.id}
              className="rounded-md border-l-2 border-vri-copper bg-muted/60 px-3 py-1.5"
              data-testid="itp-line-comment"
            >
              <p className="text-xs text-muted-foreground">
                {comment.author} — {formatDateTime(comment.created_at)}
              </p>
              <p className="whitespace-pre-wrap">{comment.body}</p>
            </li>
          ))}
        </ol>
      ) : null}
      {canComment && open ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            if (body.trim()) add.mutate()
          }}
        >
          <Textarea
            rows={2}
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder="Anything learned after signing: a retest, a correction, a note for the record…"
            aria-label="Comment"
            maxLength={4000}
            data-testid="itp-comment"
          />
          <div className="flex gap-2">
            <LoadingButton
              size="sm"
              type="submit"
              loading={add.isPending}
              disabled={!body.trim()}
              data-testid="itp-comment-save"
            >
              Add comment
            </LoadingButton>
            <Button
              size="sm"
              type="button"
              variant="outline"
              onClick={() => setOpen(false)}
            >
              Cancel
            </Button>
          </div>
        </form>
      ) : null}
      {canComment && !open ? (
        <div>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setOpen(true)}
            data-testid="itp-comment-toggle"
          >
            <MessageSquarePlus />
            Add comment
          </Button>
          <span className="text-xs text-muted-foreground">
            The note is locked because this line is signed.
          </span>
        </div>
      ) : null}
    </div>
  )
}
