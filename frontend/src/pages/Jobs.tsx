import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, RefreshCw } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { jobService } from "@/api/jobService";
import { StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { Pagination } from "@/components/common/Pagination";
import { useOptionalTenant } from "@/context/TenantContext";
import type { JobStatus, JobStatusResponse } from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

const PAGE_SIZE = 15;

export function Jobs() {
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const [jobs, setJobs] = useState<JobStatusResponse[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [statusFilter, setStatusFilter] = useState<JobStatus | "">("");
  const [taskTypeFilter, setTaskTypeFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadJobs = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await jobService.listJobs({
        organization_id: activeOrgId ?? undefined,
        status: statusFilter,
        task_type: taskTypeFilter || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setJobs(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [activeOrgId, statusFilter, taskTypeFilter, offset]);

  useEffect(() => {
    void loadJobs();
  }, [loadJobs]);

  return (
    <Card
      title="Background Review Jobs"
      subtitle="Redis & Celery asynchronous review queue"
      action={
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Filter by status"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value as JobStatus | "");
              setOffset(0);
            }}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          >
            <option value="">All Statuses</option>
            <option value="PENDING">PENDING</option>
            <option value="STARTED">STARTED</option>
            <option value="PROGRESS">PROGRESS</option>
            <option value="RETRY">RETRY</option>
            <option value="SUCCESS">SUCCESS</option>
            <option value="FAILURE">FAILURE</option>
          </select>

          <select
            aria-label="Filter by task type"
            value={taskTypeFilter}
            onChange={(e) => {
              setTaskTypeFilter(e.target.value);
              setOffset(0);
            }}
            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          >
            <option value="">All Task Types</option>
            <option value="pull_request_review">Pull Request Review</option>
            <option value="repository_review">Repository Review</option>
          </select>

          <button
            type="button"
            onClick={loadJobs}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      }
    >
      {error && (
        <div className="mb-4">
          <ErrorBanner message={error} onRetry={loadJobs} />
        </div>
      )}

      {loading ? (
        <LoadingState message="Loading background jobs..." />
      ) : jobs.length === 0 ? (
        <EmptyState
          title="No background jobs found"
          description="Submit a repository or pull request review to track Celery job execution here."
        />
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                  <th className="py-2.5 pr-4 font-medium">Job ID</th>
                  <th className="py-2.5 pr-4 font-medium">Task Type</th>
                  <th className="py-2.5 pr-4 font-medium">Status</th>
                  <th className="py-2.5 pr-4 font-medium">Stage / Progress</th>
                  <th className="py-2.5 pr-4 font-medium">Created</th>
                  <th className="py-2.5 text-right font-medium">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                {jobs.map((job) => (
                  <tr
                    key={job.job_id}
                    className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                  >
                    <td className="py-3 pr-4 font-mono text-xs text-slate-800 dark:text-slate-200">
                      {job.job_id.slice(0, 12)}...
                    </td>
                    <td className="py-3 pr-4 text-xs capitalize text-slate-700 dark:text-slate-300">
                      {job.task_type.replace(/_/g, " ")}
                    </td>
                    <td className="py-3 pr-4">
                      <StatusBadge status={job.status} />
                    </td>
                    <td className="py-3 pr-4 text-xs text-slate-600 dark:text-slate-300">
                      <div>{job.current_stage ?? "—"}</div>
                      {job.progress !== null && (
                        <div className="mt-1 h-1.5 w-32 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                          <div
                            className="h-full rounded-full bg-sky-600"
                            style={{ width: `${job.progress}%` }}
                          />
                        </div>
                      )}
                    </td>
                    <td className="py-3 pr-4 text-xs text-slate-500 dark:text-slate-400">
                      {formatDateTime(job.created_at)}
                    </td>
                    <td className="py-3 text-right">
                      <div className="inline-flex items-center gap-2">
                        {job.review_id && (
                          <Link
                            to={`/reviews/${job.review_id}`}
                            className="rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300"
                          >
                            Report #{job.review_id}
                          </Link>
                        )}
                        <Link
                          to={`/jobs/${job.job_id}`}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                        >
                          Inspect
                          <ArrowRight className="h-3.5 w-3.5" />
                        </Link>
                      </div>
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
