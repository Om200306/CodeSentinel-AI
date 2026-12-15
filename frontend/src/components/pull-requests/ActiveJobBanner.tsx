import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { Activity, ArrowRight } from "lucide-react";
import { StatusBadge } from "@/components/common/Badge";
import { useJobPolling } from "@/hooks/useJobPolling";

export function ActiveJobBanner({
  jobId,
  onCompleted,
}: {
  jobId: string;
  onCompleted?: () => void;
}) {
  const { job } = useJobPolling(jobId);

  const notifiedRef = useRef<string | null>(null);
  useEffect(() => {
    if (job?.status === "SUCCESS" && onCompleted && notifiedRef.current !== jobId) {
      notifiedRef.current = jobId;
      onCompleted();
    }
  }, [job?.status, jobId, onCompleted]);

  return (
    <div className="rounded-xl border border-sky-200 bg-sky-50/80 p-4 dark:border-sky-900/60 dark:bg-sky-950/50">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Activity className="h-5 w-5 text-sky-600 dark:text-sky-400" />
          <div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                Background Job
              </span>
              <StatusBadge status={job?.status ?? "PENDING"} />
            </div>
            <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-300">
              Job ID: <code className="font-mono">{jobId}</code>
              {job?.current_stage ? ` · ${job.current_stage}` : ""}
              {job?.progress !== null && job?.progress !== undefined
                ? ` (${job.progress}%)`
                : ""}
            </p>
            {job?.error_message && (
              <p className="mt-1 text-xs text-rose-600 dark:text-rose-400">
                {job.error_message}
              </p>
            )}
          </div>
        </div>

        <div className="flex items-center gap-2">
          {job?.status === "SUCCESS" && job.review_id && (
            <Link
              to={`/reviews/${job.review_id}`}
              className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
            >
              View Review #{job.review_id}
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          )}
          <Link
            to={`/jobs/${jobId}`}
            className="inline-flex items-center gap-1 rounded-lg border border-sky-300 bg-white px-3 py-1.5 text-xs font-medium text-sky-700 hover:bg-sky-50 dark:border-sky-800 dark:bg-slate-900 dark:text-sky-300 dark:hover:bg-slate-800"
          >
            Monitor Job
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>

      {job?.progress !== null && job?.progress !== undefined && (
        <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-sky-200 dark:bg-slate-800">
          <div
            className="h-full rounded-full bg-sky-600 transition-all duration-300"
            style={{ width: `${job.progress}%` }}
          />
        </div>
      )}
    </div>
  );
}
