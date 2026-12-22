import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ExternalLink,
  GitBranch,
  Play,
  RefreshCw,
} from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { jobService } from "@/api/jobService";
import { pullRequestService } from "@/api/pullRequestService";
import { repositoryService } from "@/api/repositoryService";
import { StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { Pagination } from "@/components/common/Pagination";
import { ActiveJobBanner } from "@/components/pull-requests/ActiveJobBanner";
import { ReadOnlyViewerBanner } from "@/components/auth/RequirePermission";
import { useOptionalTenant } from "@/context/TenantContext";
import { useToast } from "@/context/ToastContext";
import { PERM_REVIEW_RUN, useRepoPermissions } from "@/hooks/usePermission";
import type {
  GitHubPullRequestSummary,
  PullRequestHistoryItem,
  RepositoryHistoryItem,
} from "@/types/api";
import { formatDateTime, shortSha, splitFullName } from "@/utils/formatters";

const PAGE_SIZE = 10;

export function PullRequests() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const { showToast } = useToast();

  const [repos, setRepos] = useState<RepositoryHistoryItem[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState<number | null>(() => {
    const param = Number(searchParams.get("repositoryId"));
    return Number.isFinite(param) && param > 0 ? param : null;
  });

  const [tab, setTab] = useState<"github" | "reviewed">("github");
  const [ghState, setGhState] = useState<"open" | "closed" | "all">("open");
  const [githubPRs, setGithubPRs] = useState<GitHubPullRequestSummary[]>([]);
  const [persistedPRs, setPersistedPRs] = useState<PullRequestHistoryItem[]>([]);
  const [persistedTotal, setPersistedTotal] = useState(0);
  const [offset, setOffset] = useState(0);

  const [loadingRepos, setLoadingRepos] = useState(true);
  const [loadingPRs, setLoadingPRs] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [manualPrNumber, setManualPrNumber] = useState("");
  const [submittingPr, setSubmittingPr] = useState<number | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [enableMultiAgent, setEnableMultiAgent] = useState(true);

  useEffect(() => {
    let active = true;
    setLoadingRepos(true);
    repositoryService
      .listRegistered(100, 0, activeOrgId ?? undefined)
      .then((res) => {
        if (!active) return;
        setRepos(res.items);
        if (res.items.length > 0) {
          setSelectedRepoId((prev) =>
            prev && res.items.some((r) => r.id === prev) ? prev : res.items[0].id,
          );
        }
      })
      .catch((err) => {
        if (active) setError(getApiErrorMessage(err));
      })
      .finally(() => {
        if (active) setLoadingRepos(false);
      });
    return () => {
      active = false;
    };
  }, [activeOrgId]);

  const selectedRepo = useMemo(
    () => repos.find((r) => r.id === selectedRepoId) ?? null,
    [repos, selectedRepoId],
  );
  const { role: selectedRepoRole, can: canSelectedRepo } = useRepoPermissions(selectedRepoId);
  const canRunPRReview = canSelectedRepo(PERM_REVIEW_RUN);

  const loadPullRequests = useCallback(async () => {
    if (!selectedRepo) return;
    setLoadingPRs(true);
    setError(null);

    try {
      if (tab === "github") {
        const { owner, repoName } = splitFullName(selectedRepo.full_name);
        const list = await pullRequestService.listFromGitHub(
          owner,
          repoName,
          ghState,
          30,
        );
        setGithubPRs(list);
      } else {
        const res = await pullRequestService.listPersisted(
          selectedRepo.id,
          PAGE_SIZE,
          offset,
        );
        setPersistedPRs(res.items);
        setPersistedTotal(res.total);
      }
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoadingPRs(false);
    }
  }, [selectedRepo, tab, ghState, offset]);

  useEffect(() => {
    void loadPullRequests();
  }, [loadPullRequests]);

  const handleSelectRepo = (id: number) => {
    setSelectedRepoId(id);
    setOffset(0);
    setSearchParams({ repositoryId: String(id) });
  };

  const handleStartPRReview = async (pullNumber: number) => {
    if (!selectedRepo || pullNumber <= 0) return;
    const { owner, repoName } = splitFullName(selectedRepo.full_name);

    setSubmittingPr(pullNumber);
    try {
      const res = await jobService.submitPullRequestReview({
        repository_id: selectedRepo.id,
        owner,
        repo_name: repoName,
        pull_number: pullNumber,
        enable_multi_agent: enableMultiAgent,
      });
      setActiveJobId(res.job_id);
      showToast({
        title: res.deduplicated ? "Existing PR job active" : "PR review queued",
        description: `PR #${pullNumber} · Job ID: ${res.job_id}`,
        variant: "info",
      });
    } catch (err) {
      showToast({
        title: "Failed to queue PR review",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setSubmittingPr(null);
    }
  };

  if (loadingRepos) {
    return <LoadingState message="Loading repositories..." />;
  }

  if (repos.length === 0) {
    return (
      <EmptyState
        title="No registered repositories"
        description="Register a GitHub repository first to inspect and review its pull requests."
        action={
          <Link
            to="/repositories"
            className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-medium text-white hover:bg-sky-500"
          >
            Go to Repositories
          </Link>
        }
      />
    );
  }

  return (
    <div className="space-y-6">
      {activeJobId && <ActiveJobBanner jobId={activeJobId} onCompleted={loadPullRequests} />}

      <Card
        title="Repository & Pull Request Controls"
        subtitle="Select a repository to browse GitHub PRs or persisted review history"
        action={
          <label className="inline-flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
            <input
              type="checkbox"
              checked={enableMultiAgent}
              onChange={(e) => setEnableMultiAgent(e.target.checked)}
              className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            <span>Multi-Agent Mode</span>
          </label>
        }
      >
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div>
            <label
              htmlFor="pr-repo-select"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Repository
            </label>
            <select
              id="pr-repo-select"
              value={selectedRepoId ?? ""}
              onChange={(e) => handleSelectRepo(Number(e.target.value))}
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
              {repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </select>
          </div>

          {canRunPRReview ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const num = Number(manualPrNumber);
              if (Number.isInteger(num) && num > 0) {
                void handleStartPRReview(num);
                setManualPrNumber("");
              }
            }}
            className="lg:col-span-2"
          >
            <label
              htmlFor="manual-pr-input"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Start Review by PR Number
            </label>
            <div className="mt-1.5 flex gap-2">
              <input
                id="manual-pr-input"
                type="number"
                min={1}
                value={manualPrNumber}
                onChange={(e) => setManualPrNumber(e.target.value)}
                placeholder="Enter PR # (e.g. 42)"
                className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
              />
              <button
                type="submit"
                disabled={!manualPrNumber || submittingPr !== null}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                Queue PR Review
              </button>
            </div>
          </form>
          ) : (
            <div className="flex items-end lg:col-span-2">
              <ReadOnlyViewerBanner
                role={selectedRepoRole}
                message="Read-only repository permissions: triggering new PR reviews is restricted to Developers and Owners."
              />
            </div>
          )}
        </div>
      </Card>

      <Card
        title={selectedRepo ? `Pull Requests · ${selectedRepo.full_name}` : "Pull Requests"}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-lg border border-slate-200 p-0.5 dark:border-slate-700">
              <button
                type="button"
                onClick={() => setTab("github")}
                className={`rounded-md px-3 py-1 text-xs font-medium ${
                  tab === "github"
                    ? "bg-sky-600 text-white"
                    : "text-slate-600 dark:text-slate-300"
                }`}
              >
                GitHub PRs
              </button>
              <button
                type="button"
                onClick={() => {
                  setTab("reviewed");
                  setOffset(0);
                }}
                className={`rounded-md px-3 py-1 text-xs font-medium ${
                  tab === "reviewed"
                    ? "bg-sky-600 text-white"
                    : "text-slate-600 dark:text-slate-300"
                }`}
              >
                Reviewed History
              </button>
            </div>

            {tab === "github" && (
              <select
                aria-label="Filter GitHub PR state"
                value={ghState}
                onChange={(e) =>
                  setGhState(e.target.value as "open" | "closed" | "all")
                }
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
              >
                <option value="open">Open</option>
                <option value="closed">Closed</option>
                <option value="all">All</option>
              </select>
            )}

            <button
              type="button"
              onClick={loadPullRequests}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          </div>
        }
      >
        {error && (
          <div className="mb-4">
            <ErrorBanner message={error} onRetry={loadPullRequests} />
          </div>
        )}

        {loadingPRs ? (
          <LoadingState message="Fetching pull requests..." />
        ) : tab === "github" ? (
          githubPRs.length === 0 ? (
            <EmptyState
              title="No pull requests found on GitHub"
              description={`No ${ghState} pull requests were returned for this repository.`}
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    <th className="py-2.5 pr-4 font-medium">Pull Request</th>
                    <th className="py-2.5 pr-4 font-medium">Branches</th>
                    <th className="py-2.5 pr-4 font-medium">State</th>
                    <th className="py-2.5 pr-4 font-medium">Review</th>
                    <th className="py-2.5 text-right font-medium">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                  {githubPRs.map((pr) => (
                    <tr
                      key={pr.number}
                      className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    >
                      <td className="py-3 pr-4">
                        <a
                          href={pr.html_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 font-medium text-slate-900 hover:text-sky-600 dark:text-slate-100 dark:hover:text-sky-400"
                        >
                          #{pr.number} · {pr.title}
                          <ExternalLink className="h-3 w-3" />
                        </a>
                        <div className="mt-0.5 font-mono text-xs text-slate-500">
                          {shortSha(pr.head_sha)}
                        </div>
                      </td>
                      <td className="py-3 pr-4 text-xs text-slate-600 dark:text-slate-300">
                        <span className="inline-flex items-center gap-1 font-mono">
                          <GitBranch className="h-3.5 w-3.5 text-slate-400" />
                          {pr.base_branch} ← {pr.head_branch}
                        </span>
                      </td>
                      <td className="py-3 pr-4">
                        <StatusBadge status={pr.state} />
                      </td>
                      <td className="py-3 pr-4">
                        {pr.reviewed && pr.latest_review_status ? (
                          <StatusBadge status={pr.latest_review_status} />
                        ) : (
                          <span className="text-xs text-slate-400">Not reviewed</span>
                        )}
                      </td>
                      <td className="py-3 text-right">
                        <div className="inline-flex flex-wrap justify-end gap-2">
                          {pr.latest_review_id && (
                            <Link
                              to={`/reviews/${pr.latest_review_id}`}
                              className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                            >
                              View Report
                            </Link>
                          )}
                          {canRunPRReview && (
                          <button
                            type="button"
                            disabled={submittingPr === pr.number}
                            onClick={() => handleStartPRReview(pr.number)}
                            className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
                          >
                            <Play className="h-3.5 w-3.5" />
                            {submittingPr === pr.number ? "Queuing..." : "Start Review"}
                          </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )
        ) : persistedPRs.length === 0 ? (
          <EmptyState
            title="No reviewed pull requests yet"
            description="Run a PR review from the GitHub PRs tab or by PR number."
          />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    <th className="py-2.5 pr-4 font-medium">Pull Request</th>
                    <th className="py-2.5 pr-4 font-medium">Branches</th>
                    <th className="py-2.5 pr-4 font-medium">State</th>
                    <th className="py-2.5 pr-4 font-medium">Recorded</th>
                    <th className="py-2.5 text-right font-medium">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                  {persistedPRs.map((pr) => (
                    <tr
                      key={pr.id}
                      className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    >
                      <td className="py-3 pr-4">
                        <div className="font-medium text-slate-900 dark:text-slate-100">
                          #{pr.number} · {pr.title}
                        </div>
                        <div className="mt-0.5 font-mono text-xs text-slate-500">
                          {shortSha(pr.head_sha)}
                        </div>
                      </td>
                      <td className="py-3 pr-4 font-mono text-xs text-slate-600 dark:text-slate-300">
                        {pr.base_branch} ← {pr.head_branch}
                      </td>
                      <td className="py-3 pr-4">
                        <StatusBadge status={pr.state} />
                      </td>
                      <td className="py-3 pr-4 text-xs text-slate-500 dark:text-slate-400">
                        {formatDateTime(pr.created_at)}
                      </td>
                      <td className="py-3 text-right">
                        <div className="inline-flex gap-2">
                          <Link
                            to={`/history?pullRequestId=${pr.id}`}
                            className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                          >
                            View Reviews
                          </Link>
                          <button
                            type="button"
                            disabled={submittingPr === pr.number}
                            onClick={() => handleStartPRReview(pr.number)}
                            className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
                          >
                            <Play className="h-3.5 w-3.5" />
                            Re-run
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination
              total={persistedTotal}
              limit={PAGE_SIZE}
              offset={offset}
              onPageChange={setOffset}
            />
          </>
        )}
      </Card>
    </div>
  );
}
