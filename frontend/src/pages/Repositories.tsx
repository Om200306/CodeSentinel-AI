import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ExternalLink,
  FolderPlus,
  GitPullRequest,
  Play,
  Search,
} from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { jobService } from "@/api/jobService";
import { repositoryService } from "@/api/repositoryService";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { Pagination } from "@/components/common/Pagination";
import { ActiveJobBanner } from "@/components/pull-requests/ActiveJobBanner";
import { RepoReviewModal } from "@/components/repositories/RepoReviewModal";
import { useOptionalTenant } from "@/context/TenantContext";
import { PERM_REVIEW_RUN, useRepoPermissions } from "@/hooks/usePermission";
import { useToast } from "@/context/ToastContext";
import type { RepositoryHistoryItem } from "@/types/api";
import { formatDateTime, splitFullName } from "@/utils/formatters";

const PAGE_SIZE = 10;

export function Repositories() {
  const navigate = useNavigate();
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const { isOrgAdmin } = useRepoPermissions(null);
  const { showToast } = useToast();

  const [repos, setRepos] = useState<RepositoryHistoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");

  const [ownerInput, setOwnerInput] = useState("");
  const [repoInput, setRepoInput] = useState("");
  const [registering, setRegistering] = useState(false);

  const [reviewTarget, setReviewTarget] = useState<RepositoryHistoryItem | null>(
    null,
  );
  const [submittingJob, setSubmittingJob] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);

  const loadRepositories = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await repositoryService.listRegistered(
        PAGE_SIZE,
        offset,
        activeOrgId ?? undefined,
      );
      setRepos(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [activeOrgId, offset]);

  useEffect(() => {
    void loadRepositories();
  }, [loadRepositories]);

  const filteredRepos = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return repos;
    return repos.filter(
      (r) =>
        r.name.toLowerCase().includes(query) ||
        r.full_name.toLowerCase().includes(query),
    );
  }, [repos, search]);

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    let owner = ownerInput.trim();
    let repoName = repoInput.trim();

    if (!owner && repoName.includes("/")) {
      const parts = splitFullName(repoName);
      owner = parts.owner;
      repoName = parts.repoName;
    }

    if (!owner || !repoName) {
      showToast({
        title: "Missing repository details",
        description: "Enter both GitHub owner and repository name.",
        variant: "warning",
      });
      return;
    }

    setRegistering(true);
    try {
      const created = await repositoryService.registerRepository(owner, repoName);
      showToast({
        title: "Repository registered",
        description: `${created.full_name} is ready for reviews.`,
        variant: "success",
      });
      setOwnerInput("");
      setRepoInput("");
      setOffset(0);
      await loadRepositories();
    } catch (err) {
      showToast({
        title: "Registration failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setRegistering(false);
    }
  };

  const handleStartRepoReview = async (
    owner: string,
    repoName: string,
    branch: string,
    enableMultiAgent = true,
  ) => {
    setSubmittingJob(true);
    try {
      const res = await jobService.submitRepositoryReview({
        ...(reviewTarget ? { repository_id: reviewTarget.id } : {}),
        owner,
        repo_name: repoName,
        branch,
        enable_multi_agent: enableMultiAgent,
      });
      setActiveJobId(res.job_id);
      setReviewTarget(null);
      showToast({
        title: res.deduplicated ? "Existing job active" : "Repository review queued",
        description: `Job ID: ${res.job_id}`,
        variant: "info",
      });
    } catch (err) {
      showToast({
        title: "Failed to queue review",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setSubmittingJob(false);
    }
  };

  return (
    <div className="space-y-6">
      {activeJobId && <ActiveJobBanner jobId={activeJobId} />}

      {activeOrgId === null ? (
      <Card
        title="Register GitHub Repository"
        subtitle="Resolves authentic repository metadata from GitHub API"
      >
        <form
          onSubmit={handleRegister}
          className="grid grid-cols-1 gap-3 sm:grid-cols-3"
        >
          <input
            type="text"
            value={ownerInput}
            onChange={(e) => setOwnerInput(e.target.value)}
            placeholder="Owner (e.g. octocat)"
            className="rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
          <input
            type="text"
            value={repoInput}
            onChange={(e) => setRepoInput(e.target.value)}
            placeholder="Repository name (or owner/repo)"
            className="rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
          <button
            type="submit"
            disabled={registering}
            className="inline-flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-50"
          >
            <FolderPlus className="h-4 w-4" />
            {registering ? "Registering..." : "Register Repository"}
          </button>
        </form>
      </Card>
      ) : isOrgAdmin ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300">
          <span>
            Connect new repositories to <strong>{tenant?.activeOrg?.name}</strong> using GitHub App installations.
          </span>
          <Link
            to="/organizations"
            className="font-semibold text-sky-600 hover:underline dark:text-sky-400"
          >
            Go to Organization Console →
          </Link>
        </div>
      ) : null}

      <Card
        title="Registered Repositories"
        subtitle={`${total} total repositories`}
        action={
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter repositories..."
              className="rounded-lg border border-slate-200 bg-white pl-9 pr-3 py-1.5 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            />
          </div>
        }
      >
        {error && (
          <div className="mb-4">
            <ErrorBanner message={error} onRetry={loadRepositories} />
          </div>
        )}

        {loading ? (
          <LoadingState message="Loading repositories..." />
        ) : filteredRepos.length === 0 ? (
          <EmptyState
            title="No repositories found"
            description="Register a GitHub repository above to start reviewing branches and pull requests."
          />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                    <th className="py-2.5 pr-4 font-medium">Repository</th>
                    <th className="py-2.5 pr-4 font-medium">Role</th>
                    <th className="py-2.5 pr-4 font-medium">Reviewed PRs</th>
                    <th className="py-2.5 pr-4 font-medium">Registered</th>
                    <th className="py-2.5 text-right font-medium">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                  {filteredRepos.map((repo) => (
                    <tr
                      key={repo.id}
                      className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    >
                      <td className="py-3 pr-4">
                        <div className="font-medium text-slate-900 dark:text-slate-100">
                          {repo.name}
                        </div>
                        <a
                          href={repo.html_url}
                          target="_blank"
                          rel="noreferrer"
                          className="mt-0.5 inline-flex items-center gap-1 text-xs text-sky-600 hover:underline dark:text-sky-400"
                        >
                          {repo.full_name}
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      </td>
                      <td className="py-3 pr-4">
                        <span className="rounded bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold uppercase text-sky-700 dark:text-sky-300">
                          {tenant?.getRepoRole(repo.id) ?? "owner"}
                        </span>
                      </td>
                      <td className="py-3 pr-4 text-slate-700 dark:text-slate-300">
                        {repo.pull_request_count}
                      </td>
                      <td className="py-3 pr-4 text-xs text-slate-500 dark:text-slate-400">
                        {formatDateTime(repo.created_at)}
                      </td>
                      <td className="py-3 text-right">
                        <div className="inline-flex flex-wrap justify-end gap-2">
                          <button
                            type="button"
                            onClick={() =>
                              navigate(`/pull-requests?repositoryId=${repo.id}`)
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                          >
                            <GitPullRequest className="h-3.5 w-3.5" />
                            Pull Requests
                          </button>
                          {(tenant
                            ? tenant.hasRepoPermission(repo.id, PERM_REVIEW_RUN) ||
                              tenant.getRepoRole(repo.id) === null
                            : true) && (
                            <button
                              type="button"
                              onClick={() => setReviewTarget(repo)}
                              className="inline-flex items-center gap-1 rounded-lg bg-sky-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-sky-500"
                            >
                              <Play className="h-3.5 w-3.5" />
                              Review Branch
                            </button>
                          )}
                          <Link
                            to={`/repositories/${repo.id}`}
                            className="inline-flex items-center rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                          >
                            Manage
                          </Link>
                          <Link
                            to={`/history?repositoryId=${repo.id}`}
                            className="inline-flex items-center rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                          >
                            History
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

      <RepoReviewModal
        repository={reviewTarget}
        submitting={submittingJob}
        onClose={() => setReviewTarget(null)}
        onSubmit={handleStartRepoReview}
      />
    </div>
  );
}
