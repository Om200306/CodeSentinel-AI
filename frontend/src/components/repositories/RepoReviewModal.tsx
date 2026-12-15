import { useEffect, useState } from "react";
import { Play, X } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { repositoryService } from "@/api/repositoryService";
import type { GitHubBranch, RepositoryHistoryItem } from "@/types/api";
import { splitFullName } from "@/utils/formatters";

interface RepoReviewModalProps {
  repository: RepositoryHistoryItem | null;
  submitting: boolean;
  onClose: () => void;
  onSubmit: (owner: string, repoName: string, branch: string, enableMultiAgent: boolean) => void;
}

export function RepoReviewModal({
  repository,
  submitting,
  onClose,
  onSubmit,
}: RepoReviewModalProps) {
  const [branches, setBranches] = useState<GitHubBranch[]>([]);
  const [branch, setBranch] = useState("main");
  const [enableMultiAgent, setEnableMultiAgent] = useState(true);
  const [loadingBranches, setLoadingBranches] = useState(false);
  const [branchError, setBranchError] = useState<string | null>(null);

  useEffect(() => {
    if (!repository) return;
    const { owner, repoName } = splitFullName(repository.full_name);
    if (!owner) return;

    let active = true;
    setLoadingBranches(true);
    setBranchError(null);

    repositoryService
      .getBranches(owner, repoName)
      .then((list) => {
        if (!active) return;
        setBranches(list);
        if (list.length > 0 && !list.some((b) => b.branch_name === "main")) {
          setBranch(list[0].branch_name);
        } else {
          setBranch("main");
        }
      })
      .catch((err) => {
        if (active) {
          setBranchError(getApiErrorMessage(err));
        }
      })
      .finally(() => {
        if (active) setLoadingBranches(false);
      });

    return () => {
      active = false;
    };
  }, [repository]);

  if (!repository) return null;
  const { owner, repoName } = splitFullName(repository.full_name);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="repo-review-modal-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4"
    >
      <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white shadow-xl dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4 dark:border-slate-800">
          <h3
            id="repo-review-modal-title"
            className="text-base font-semibold text-slate-900 dark:text-slate-100"
          >
            Run Repository Review
          </h3>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="rounded p-1 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            onSubmit(owner, repoName, branch, enableMultiAgent);
          }}
          className="space-y-4 p-5"
        >
          <div>
            <p className="text-xs text-slate-500 dark:text-slate-400">Repository</p>
            <p className="mt-0.5 font-medium text-slate-900 dark:text-slate-100">
              {repository.full_name}
            </p>
          </div>

          <div>
            <label
              htmlFor="repo-branch-select"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Target Branch
            </label>
            {branches.length > 0 ? (
              <select
                id="repo-branch-select"
                value={branch}
                onChange={(e) => setBranch(e.target.value)}
                className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
              >
                {branches.map((b) => (
                  <option key={b.branch_name} value={b.branch_name}>
                    {b.branch_name} {b.protected ? "(protected)" : ""}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id="repo-branch-select"
                type="text"
                value={branch}
                onChange={(e) => setBranch(e.target.value)}
                required
                placeholder="main"
                className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
              />
            )}
            {loadingBranches && (
              <p className="mt-1 text-xs text-slate-500">Loading branches from GitHub...</p>
            )}
            {branchError && (
              <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                Could not load branch list ({branchError}). Enter branch name manually.
              </p>
            )}
          </div>

          <label className="flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-700 dark:border-slate-700 dark:text-slate-300">
            <input
              type="checkbox"
              checked={enableMultiAgent}
              onChange={(e) => setEnableMultiAgent(e.target.checked)}
              className="rounded border-slate-300 text-sky-600 focus:ring-sky-500"
            />
            <span>Enable Phase 13 Multi-Agent Deep Analysis (cross-file + RAG + memory)</span>
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || !branch.trim()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              {submitting ? "Submitting..." : "Start Async Review"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
