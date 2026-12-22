import { useMemo, useState } from "react";
import { ExternalLink, Send } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { reviewService } from "@/api/reviewService";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { EmptyState } from "@/components/common/EmptyState";
import { ReadOnlyViewerBanner } from "@/components/auth/RequirePermission";
import { useToast } from "@/context/ToastContext";
import { PERM_PR_PUBLISH, useRepoPermissions } from "@/hooks/usePermission";
import type {
  PRReviewPublishResponse,
  ReviewDetailResponse,
  ReviewEvent,
} from "@/types/api";

interface PublishReviewPanelProps {
  review: ReviewDetailResponse;
  onPublished: () => void;
}

function parseRepoFromUrl(htmlUrl: string): { owner: string; repoName: string } | null {
  try {
    const parsed = new URL(htmlUrl);
    const parts = parsed.pathname.split("/").filter(Boolean);
    if (parts.length >= 2) {
      return { owner: parts[0], repoName: parts[1] };
    }
  } catch {
    return null;
  }
  return null;
}

export function PublishReviewPanel({
  review,
  onPublished,
}: PublishReviewPanelProps) {
  const { showToast } = useToast();
  const targetRepoId = review.repository_id ?? review.pull_request?.repository_id ?? null;
  const { role: repoRole, can } = useRepoPermissions(targetRepoId);
  const canPublish = can(PERM_PR_PUBLISH);

  const [eventType, setEventType] = useState<ReviewEvent>("COMMENT");
  const [body, setBody] = useState<string>(
    review.summary?.trim() || "CodeSentinel AI automated code review.",
  );
  const [selectedCommentIds, setSelectedCommentIds] = useState<number[]>(() => {
    const draftIds = review.review_comments
      .filter((c) => c.status === "draft")
      .map((c) => c.id);
    return draftIds.length > 0
      ? draftIds
      : review.review_comments.map((c) => c.id);
  });
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [publishResult, setPublishResult] =
    useState<PRReviewPublishResponse | null>(null);

  const repoInfo = useMemo(() => {
    if (!review.pull_request) return null;
    return parseRepoFromUrl(review.pull_request.html_url);
  }, [review.pull_request]);

  const selectedComments = useMemo(
    () =>
      review.review_comments.filter((c) => selectedCommentIds.includes(c.id)),
    [review.review_comments, selectedCommentIds],
  );

  const approveWithCommentsBlocked =
    eventType === "APPROVE" && selectedComments.length > 0;

  if (!review.pull_request || !repoInfo) {
    return null;
  }

  if (!canPublish) {
    return (
      <Card
        title="GitHub PR Review Publishing"
        subtitle="Controlled by repository role and owner publishing policy"
      >
        <ReadOnlyViewerBanner
          role={repoRole}
          message="Publishing reviews to GitHub is restricted to the Repository Owner (or Developers when explicitly enabled by repository policy)."
        />
      </Card>
    );
  }

  const toggleComment = (id: number) => {
    setSelectedCommentIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const handlePublish = async () => {
    if (!review.pull_request || !repoInfo) return;

    setPublishing(true);
    try {
      const res = await reviewService.publishReview({
        owner: repoInfo.owner,
        repo_name: repoInfo.repoName,
        pull_number: review.pull_request.number,
        event: eventType,
        body: body.trim(),
        comments: selectedComments.map((c) => ({
          file_path: c.file_path,
          line: c.line,
          side: "RIGHT",
          severity: c.severity,
          title: `${c.file_path}:${c.line}`,
          body: c.body,
        })),
        head_sha: review.head_sha,
        db_review_id: review.id,
      });

      setPublishResult(res);
      setConfirmOpen(false);
      showToast({
        title: "GitHub review published",
        description: `Review #${res.review_id} (${res.state}) submitted.`,
        variant: "success",
      });
      onPublished();
    } catch (err) {
      showToast({
        title: "Failed to publish GitHub review",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setPublishing(false);
    }
  };

  return (
    <Card
      title="GitHub Review Approval & Publishing"
      subtitle="Phase 8 human-in-the-loop review preview — nothing is published without your confirmation"
      action={
        <StatusBadge status={review.status} />
      }
    >
      <div className="space-y-5">
        {(review.github_review_url || publishResult?.review_url) && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50 p-3.5 text-xs text-emerald-900 dark:border-emerald-900/60 dark:bg-emerald-950/50 dark:text-emerald-200">
            <span>
              Published on GitHub (Review ID:{" "}
              <strong>
                {publishResult?.review_id ?? review.github_review_id}
              </strong>
              )
            </span>
            <a
              href={publishResult?.review_url ?? review.github_review_url ?? "#"}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 font-semibold underline"
            >
              View on GitHub
              <ExternalLink className="h-3.5 w-3.5" />
            </a>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div>
            <label
              htmlFor="review-event-select"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Review Action
            </label>
            <select
              id="review-event-select"
              value={eventType}
              onChange={(e) => setEventType(e.target.value as ReviewEvent)}
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
              <option value="COMMENT">COMMENT</option>
              <option value="APPROVE">APPROVE</option>
              <option value="REQUEST_CHANGES">REQUEST_CHANGES</option>
            </select>
          </div>

          <div className="lg:col-span-2">
            <label
              htmlFor="review-summary-body"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Review Summary Body
            </label>
            <textarea
              id="review-summary-body"
              rows={3}
              value={body}
              onChange={(e) => setBody(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            />
          </div>
        </div>

        <div>
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
              Inline Review Comments ({selectedComments.length}/
              {review.review_comments.length} selected)
            </h3>
            {review.review_comments.length > 0 && (
              <div className="flex gap-2 text-xs">
                <button
                  type="button"
                  onClick={() =>
                    setSelectedCommentIds(review.review_comments.map((c) => c.id))
                  }
                  className="text-sky-600 hover:underline dark:text-sky-400"
                >
                  Select all
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedCommentIds([])}
                  className="text-slate-500 hover:underline"
                >
                  Clear
                </button>
              </div>
            )}
          </div>

          {review.review_comments.length === 0 ? (
            <EmptyState
              title="No inline comments generated"
              description="You can still submit a summary COMMENT, APPROVE, or REQUEST_CHANGES review."
            />
          ) : (
            <div className="space-y-2.5">
              {review.review_comments.map((comment) => {
                const checked = selectedCommentIds.includes(comment.id);
                return (
                  <label
                    key={comment.id}
                    className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3.5 transition-colors ${
                      checked
                        ? "border-sky-300 bg-sky-50/40 dark:border-sky-800 dark:bg-sky-950/30"
                        : "border-slate-200 dark:border-slate-800"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleComment(comment.id)}
                      className="mt-1 h-4 w-4 rounded border-slate-300 text-sky-600"
                    />
                    <div className="flex-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <code className="font-mono text-xs font-medium text-slate-900 dark:text-slate-100">
                          {comment.file_path}:{comment.line}
                        </code>
                        <SeverityBadge severity={comment.severity} />
                        <StatusBadge status={comment.status} />
                      </div>
                      <p className="mt-1.5 whitespace-pre-wrap text-xs text-slate-700 dark:text-slate-300">
                        {comment.body}
                      </p>
                    </div>
                  </label>
                );
              })}
            </div>
          )}
        </div>

        {approveWithCommentsBlocked && (
          <p className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
            GitHub and Phase 8 safety rules disallow combining{" "}
            <strong>APPROVE</strong> with inline comments. Uncheck inline comments
            or submit a <strong>COMMENT</strong> review first.
          </p>
        )}

        <div className="flex justify-end">
          <button
            type="button"
            disabled={!body.trim() || approveWithCommentsBlocked}
            onClick={() => setConfirmOpen(true)}
            className="inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Send className="h-4 w-4" />
            Preview & Publish to GitHub
          </button>
        </div>
      </div>

      <ConfirmDialog
        open={confirmOpen}
        title="Confirm GitHub Review Publishing"
        description={`You are about to publish a ${eventType} review to ${repoInfo.owner}/${repoInfo.repoName} PR #${review.pull_request.number} against head SHA ${review.head_sha.slice(0, 7)}.`}
        confirmLabel="Publish Review"
        loading={publishing}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={handlePublish}
      >
        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300">
          <p>
            <strong>Event:</strong> {eventType}
          </p>
          <p className="mt-1">
            <strong>Inline comments included:</strong> {selectedComments.length}
          </p>
          <p className="mt-1 whitespace-pre-wrap">
            <strong>Summary:</strong> {body}
          </p>
        </div>
      </ConfirmDialog>
    </Card>
  );
}
