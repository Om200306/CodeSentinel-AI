import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  AlertOctagon,
  Bug,
  CheckCircle2,
  FileSearch,
  FolderGit2,
  GitPullRequest,
  RefreshCw,
} from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { historyService } from "@/api/historyService";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { RecentActivityTable } from "@/components/dashboard/RecentActivityTable";
import { SeverityChart } from "@/components/dashboard/SeverityChart";
import { StatCard } from "@/components/dashboard/StatCard";
import { TestExecutionChart } from "@/components/dashboard/TestExecutionChart";
import { useOptionalTenant } from "@/context/TenantContext";
import { useRepoPermissions } from "@/hooks/usePermission";
import type { DashboardSummaryResponse } from "@/types/api";

export function Dashboard() {
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const { canAnyReviewableRepo } = useRepoPermissions(null);
  const [summary, setSummary] = useState<DashboardSummaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await historyService.getDashboardSummary(activeOrgId ?? undefined);
      setSummary(data);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [activeOrgId]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  if (loading) {
    return <LoadingState message="Loading dashboard metrics..." />;
  }

  if (error) {
    return <ErrorBanner message={error} onRetry={loadDashboard} />;
  }

  if (!summary) {
    return null;
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Real-time overview from PostgreSQL review history and sandbox test results.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={loadDashboard}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
          <Link
            to="/repositories"
            className="rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-sky-500"
          >
            Manage Repositories
          </Link>
          {canAnyReviewableRepo && (
            <Link
              to="/pull-requests"
              className="rounded-lg border border-sky-200 bg-sky-50 px-3.5 py-2 text-xs font-medium text-sky-700 hover:bg-sky-100 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-300 dark:hover:bg-sky-900/60"
            >
              Review Pull Request
            </Link>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <StatCard
          label="Registered Repositories"
          value={summary.total_repositories}
          icon={<FolderGit2 className="h-5 w-5" />}
        />
        <StatCard
          label="Pull Requests Reviewed"
          value={summary.total_pull_requests}
          icon={<GitPullRequest className="h-5 w-5" />}
          accentClass="bg-indigo-500/10 text-indigo-600 dark:text-indigo-400"
        />
        <StatCard
          label="Total Code Reviews"
          value={summary.total_reviews}
          icon={<FileSearch className="h-5 w-5" />}
          accentClass="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
        />
        <StatCard
          label="Total Findings"
          value={summary.total_findings}
          icon={<Bug className="h-5 w-5" />}
          accentClass="bg-amber-500/10 text-amber-600 dark:text-amber-400"
        />
        <StatCard
          label="Critical & High Issues"
          value={summary.critical_high_findings}
          icon={<AlertOctagon className="h-5 w-5" />}
          accentClass="bg-rose-500/10 text-rose-600 dark:text-rose-400"
        />
        <StatCard
          label="Sandbox Test Runs"
          value={`${summary.passed_test_executions} / ${summary.failed_test_executions}`}
          helper="Passed / Failed executions"
          icon={<CheckCircle2 className="h-5 w-5" />}
          accentClass="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
        />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <SeverityChart
          distribution={summary.severity_distribution}
          totalFindings={summary.total_findings}
        />
        <TestExecutionChart
          passed={summary.passed_test_executions}
          failed={summary.failed_test_executions}
          skipped={summary.skipped_test_executions}
        />
      </div>

      <RecentActivityTable reviews={summary.recent_reviews} />
    </div>
  );
}
