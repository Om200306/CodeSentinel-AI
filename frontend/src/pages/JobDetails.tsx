import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, RefreshCw } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { jobService } from "@/api/jobService";
import { StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useJobPolling } from "@/hooks/useJobPolling";
import type { JobResultResponse } from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

function getPollPreference(): number {
  if (typeof window === "undefined") return 2500;
  const parsed = Number(window.localStorage.getItem("codesentinel-poll-interval"));
  return Number.isFinite(parsed) && parsed >= 1000 ? parsed : 2500;
}

export function JobDetails() {
  const { jobId } = useParams<{ jobId: string }>();
  const { job, loading, error, isActive, refresh } = useJobPolling(
    jobId,
    getPollPreference(),
  );
  const [resultData, setResultData] = useState<JobResultResponse | null>(null);
  const [resultError, setResultError] = useState<string | null>(null);

  useEffect(() => {
    if (!jobId || !job || job.status !== "SUCCESS") return;
    let active = true;
    jobService
      .getJobResult(jobId)
      .then((res) => {
        if (active) setResultData(res);
      })
      .catch((err) => {
        if (active) setResultError(getApiErrorMessage(err));
      });
    return () => {
      active = false;
    };
  }, [jobId, job]);

  if (loading && !job) {
    return <LoadingState message="Loading background job details..." />;
  }

  if (error && !job) {
    return <ErrorBanner message={error} onRetry={refresh} />;
  }

  if (!job) {
    return null;
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/jobs"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
        >
          <ArrowLeft className="h-4 w-4" />
          Back to Background Jobs
        </Link>

        <button
          type="button"
          onClick={refresh}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${isActive ? "animate-spin" : ""}`} />
          {isActive ? "Polling live..." : "Refresh"}
        </button>
      </div>

      <Card
        title="Job Execution Status"
        subtitle={`Task ID: ${job.job_id}`}
        action={<StatusBadge status={job.status} />}
      >
        <div className="space-y-5">
          {job.progress !== null && (
            <div>
              <div className="mb-1.5 flex items-center justify-between text-xs">
                <span className="font-medium text-slate-700 dark:text-slate-300">
                  {job.current_stage ?? "Processing"}
                </span>
                <span className="font-mono text-slate-500">{job.progress}%</span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                <div
                  className="h-full rounded-full bg-sky-600 transition-all duration-300"
                  style={{ width: `${job.progress}%` }}
                />
              </div>
            </div>
          )}

          <dl className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Task Type</dt>
              <dd className="mt-1 font-medium capitalize text-slate-900 dark:text-slate-100">
                {job.task_type.replace(/_/g, " ")}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Created At</dt>
              <dd className="mt-1 text-slate-800 dark:text-slate-200">
                {formatDateTime(job.created_at)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Started At</dt>
              <dd className="mt-1 text-slate-800 dark:text-slate-200">
                {formatDateTime(job.started_at)}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-slate-500 dark:text-slate-400">Completed At</dt>
              <dd className="mt-1 text-slate-800 dark:text-slate-200">
                {formatDateTime(job.completed_at)}
              </dd>
            </div>
          </dl>

          {job.error_message && (
            <ErrorBanner message={job.error_message} />
          )}

          {resultError && (
            <ErrorBanner message={resultError} />
          )}

          {job.review_id && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50 p-4 dark:border-emerald-900/60 dark:bg-emerald-950/50">
              <div>
                <p className="text-sm font-semibold text-emerald-900 dark:text-emerald-100">
                  Review Ready (#{job.review_id})
                </p>
                {resultData?.review?.summary && (
                  <p className="mt-0.5 text-xs text-emerald-800 dark:text-emerald-300">
                    {resultData.review.summary}
                  </p>
                )}
              </div>
              <Link
                to={`/reviews/${job.review_id}`}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-medium text-white hover:bg-emerald-500"
              >
                Open Review Report
                <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            </div>
          )}
        </div>
      </Card>
    </div>
  );
}
