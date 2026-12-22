import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowRight, RefreshCw } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { historyService } from "@/api/historyService";
import { repositoryService } from "@/api/repositoryService";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { Pagination } from "@/components/common/Pagination";
import { useOptionalTenant } from "@/context/TenantContext";
import type { RepositoryHistoryItem, ReviewHistoryItem } from "@/types/api";
import { formatDateTime, shortSha } from "@/utils/formatters";

const PAGE_SIZE = 15;

export function ReviewHistory() {
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const [searchParams] = useSearchParams();

  const [repos, setRepos] = useState<RepositoryHistoryItem[]>([]);
  const [reviews, setReviews] = useState<ReviewHistoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);

  const [repositoryId, setRepositoryId] = useState<string>(
    () => searchParams.get("repositoryId") ?? "",
  );
  const [pullRequestId, setPullRequestId] = useState<string>(
    () => searchParams.get("pullRequestId") ?? "",
  );
  const [reviewType, setReviewType] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    repositoryService
      .listRegistered(100, 0, activeOrgId ?? undefined)
      .then((res) => setRepos(res.items))
      .catch(() => {
        // Non-blocking; history list still loads.
      });
  }, [activeOrgId]);

  const loadHistory = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const parsedRepo = Number(repositoryId);
      const parsedPr = Number(pullRequestId);
      const res = await historyService.listReviews({
        organization_id: activeOrgId ?? undefined,
        repository_id:
          repositoryId && Number.isFinite(parsedRepo) ? parsedRepo : undefined,
        pull_request_id:
          pullRequestId && Number.isFinite(parsedPr) ? parsedPr : undefined,
        review_type: reviewType || undefined,
        status: statusFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setReviews(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [activeOrgId, repositoryId, pullRequestId, reviewType, statusFilter, offset]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  return (
    <Card
      title="Code Review History"
      subtitle={`${total} persisted reviews in PostgreSQL`}
      action={
        <button
          type="button"
          onClick={loadHistory}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      }
    >
      <div className="mb-5 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <select
          aria-label="Filter by repository"
          value={repositoryId}
          onChange={(e) => {
            setRepositoryId(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        >
          <option value="">All Repositories</option>
          {repos.map((r) => (
            <option key={r.id} value={r.id}>
              {r.full_name}
            </option>
          ))}
        </select>

        <input
          type="number"
          min={1}
          value={pullRequestId}
          onChange={(e) => {
            setPullRequestId(e.target.value);
            setOffset(0);
          }}
          placeholder="Filter by PR record ID..."
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        />

        <select
          aria-label="Filter by review type"
          value={reviewType}
          onChange={(e) => {
            setReviewType(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        >
          <option value="">All Review Types</option>
          <option value="pull_request">Pull Request</option>
          <option value="repository">Repository Branch</option>
        </select>

        <select
          aria-label="Filter by review status"
          value={statusFilter}
          onChange={(e) => {
            setStatusFilter(e.target.value);
            setOffset(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        >
          <option value="">All Statuses</option>
          <option value="completed">Completed</option>
          <option value="published">Published</option>
        </select>
      </div>

      {error && (
        <div className="mb-4">
          <ErrorBanner message={error} onRetry={loadHistory} />
        </div>
      )}

      {loading ? (
        <LoadingState message="Loading review history..." />
      ) : reviews.length === 0 ? (
        <EmptyState
          title="No reviews found"
          description="No persisted code reviews match the selected filters."
        />
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                  <th className="py-2.5 pr-4 font-medium">Review</th>
                  <th className="py-2.5 pr-4 font-medium">Target</th>
                  <th className="py-2.5 pr-4 font-medium">Commit</th>
                  <th className="py-2.5 pr-4 font-medium">Risk</th>
                  <th className="py-2.5 pr-4 font-medium">Status</th>
                  <th className="py-2.5 pr-4 font-medium">Date</th>
                  <th className="py-2.5 text-right font-medium">Report</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                {reviews.map((rev) => (
                  <tr
                    key={rev.id}
                    className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                  >
                    <td className="py-3 pr-4">
                      <div className="font-medium text-slate-900 dark:text-slate-100">
                        Review #{rev.id}
                      </div>
                      <div className="text-xs capitalize text-slate-500">
                        {rev.review_type.replace("_", " ")}
                      </div>
                    </td>
                    <td className="py-3 pr-4">
                      <div className="font-medium text-slate-800 dark:text-slate-200">
                        {rev.repository_full_name ?? "Repository"}
                      </div>
                      <div className="text-xs text-slate-500 dark:text-slate-400">
                        {rev.pull_request_number
                          ? `PR #${rev.pull_request_number}: ${rev.pull_request_title ?? ""}`
                          : `Branch: ${rev.branch ?? "main"}`}
                      </div>
                    </td>
                    <td className="py-3 pr-4 font-mono text-xs text-slate-600 dark:text-slate-300">
                      {shortSha(rev.head_sha)}
                    </td>
                    <td className="py-3 pr-4">
                      <SeverityBadge severity={rev.overall_risk} />
                    </td>
                    <td className="py-3 pr-4">
                      <StatusBadge status={rev.status} />
                    </td>
                    <td className="py-3 pr-4 text-xs text-slate-500 dark:text-slate-400">
                      {formatDateTime(rev.created_at)}
                    </td>
                    <td className="py-3 text-right">
                      <Link
                        to={`/reviews/${rev.id}`}
                        className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500"
                      >
                        Open
                        <ArrowRight className="h-3.5 w-3.5" />
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pagination
            total={total}
            limit={PAGE_SIZE}
            offset={offset}
            onPageChange={setOffset}
          />
        </>
      )}
    </Card>
  );
}
