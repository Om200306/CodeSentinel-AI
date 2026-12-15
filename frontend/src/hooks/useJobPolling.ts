import { useCallback, useEffect, useState } from "react";
import { getApiErrorMessage } from "@/api/axios";
import { jobService } from "@/api/jobService";
import type { JobStatus, JobStatusResponse } from "@/types/api";

const ACTIVE_STATUSES = new Set<JobStatus>([
  "PENDING",
  "STARTED",
  "PROGRESS",
  "RETRY",
]);

export function useJobPolling(jobId: string | undefined, intervalMs = 2500) {
  const [job, setJob] = useState<JobStatusResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(Boolean(jobId));
  const [error, setError] = useState<string | null>(null);

  const fetchStatus = useCallback(async () => {
    if (!jobId) {
      return null;
    }
    try {
      const data = await jobService.getJobStatus(jobId);
      setJob(data);
      setError(null);
      return data;
    } catch (err) {
      setError(getApiErrorMessage(err));
      return null;
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    if (!jobId) {
      setJob(null);
      setLoading(false);
      return;
    }

    let cancelled = false;
    let timerId: number | undefined;

    const poll = async () => {
      const current = await fetchStatus();
      if (cancelled) {
        return;
      }
      if (current && ACTIVE_STATUSES.has(current.status)) {
        timerId = window.setTimeout(poll, intervalMs);
      }
    };

    setLoading(true);
    void poll();

    return () => {
      cancelled = true;
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
  }, [jobId, intervalMs, fetchStatus]);

  return {
    job,
    loading,
    error,
    isActive: job ? ACTIVE_STATUSES.has(job.status) : false,
    refresh: fetchStatus,
  };
}
