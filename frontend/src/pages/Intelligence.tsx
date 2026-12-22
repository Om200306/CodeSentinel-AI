import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Brain,
  CheckCircle2,
  GitFork,
  Layers,
  Search,
  Trash2,
  XCircle,
} from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { intelligenceService } from "@/api/intelligenceService";
import { memoryService } from "@/api/memoryService";
import { repositoryService } from "@/api/repositoryService";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { ReadOnlyViewerBanner } from "@/components/auth/RequirePermission";
import { useOptionalTenant } from "@/context/TenantContext";
import { useToast } from "@/context/ToastContext";
import {
  PERM_MEMORY_CLEAR,
  PERM_MEMORY_WRITE,
  PERM_REVIEW_RUN,
  useRepoPermissions,
} from "@/hooks/usePermission";
import type {
  CrossFileAnalysisResult,
  RepositoryArchitectureResponse,
  RepositoryHistoryItem,
  RetrievedCodeChunk,
  ReviewMemoryItem,
} from "@/types/api";
import { formatDateTime, splitFullName } from "@/utils/formatters";

export function Intelligence() {
  const tenant = useOptionalTenant();
  const activeOrgId = tenant?.activeOrgId ?? null;
  const { showToast } = useToast();

  const [repos, setRepos] = useState<RepositoryHistoryItem[]>([]);
  const [selectedRepoId, setSelectedRepoId] = useState<number | null>(null);
  const [branch, setBranch] = useState("main");
  const [loadingRepos, setLoadingRepos] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Architecture & Cross-file state
  const [architecture, setArchitecture] =
    useState<RepositoryArchitectureResponse | null>(null);
  const [loadingArch, setLoadingArch] = useState(false);
  const [crossFileResult, setCrossFileResult] =
    useState<CrossFileAnalysisResult | null>(null);
  const [loadingCrossFile, setLoadingCrossFile] = useState(false);

  // Semantic search state
  const [commitSha, setCommitSha] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<RetrievedCodeChunk[]>([]);
  const [searching, setSearching] = useState(false);

  // Review memory state
  const [memories, setMemories] = useState<ReviewMemoryItem[]>([]);
  const [memoryTotal, setMemoryTotal] = useState(0);
  const [memoryEnabled, setMemoryEnabled] = useState(true);
  const [memoryStatusFilter, setMemoryStatusFilter] = useState("");
  const [loadingMemory, setLoadingMemory] = useState(false);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);

  useEffect(() => {
    let active = true;
    setLoadingRepos(true);
    repositoryService
      .listRegistered(100, 0, activeOrgId ?? undefined)
      .then((res) => {
        if (!active) return;
        setRepos(res.items);
        if (res.items.length > 0) {
          setSelectedRepoId(res.items[0].id);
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
  const canRunCrossFile = canSelectedRepo(PERM_REVIEW_RUN);
  const canWriteMemory = canSelectedRepo(PERM_MEMORY_WRITE);
  const canClearMemory = canSelectedRepo(PERM_MEMORY_CLEAR);

  const loadMemories = useCallback(async () => {
    if (!selectedRepoId) return;
    setLoadingMemory(true);
    try {
      const res = await memoryService.listMemories(selectedRepoId, {
        status: memoryStatusFilter || undefined,
        limit: 50,
      });
      setMemories(res.items);
      setMemoryTotal(res.total);
      setMemoryEnabled(res.memory_enabled);
    } catch (err) {
      showToast({
        title: "Failed to load review memory",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setLoadingMemory(false);
    }
  }, [selectedRepoId, memoryStatusFilter, showToast]);

  useEffect(() => {
    if (selectedRepoId) {
      void loadMemories();
    }
  }, [selectedRepoId, loadMemories]);

  const handleLoadArchitecture = async () => {
    if (!selectedRepoId) return;
    setLoadingArch(true);
    try {
      const res = await intelligenceService.getRepositoryArchitecture(
        selectedRepoId,
        branch.trim() || "main",
      );
      setArchitecture(res);
      if (res.commit_sha) {
        setCommitSha(res.commit_sha);
      }
    } catch (err) {
      showToast({
        title: "Architecture analysis failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setLoadingArch(false);
    }
  };

  const handleRunCrossFile = async () => {
    if (!selectedRepo) return;
    const { owner, repoName } = splitFullName(selectedRepo.full_name);
    if (!owner) return;

    setLoadingCrossFile(true);
    try {
      const res = await intelligenceService.runCrossFileReview({
        repository_id: selectedRepo.id,
        owner,
        repo_name: repoName,
        branch: branch.trim() || "main",
      });
      setCrossFileResult(res);
    } catch (err) {
      showToast({
        title: "Cross-file review failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setLoadingCrossFile(false);
    }
  };

  const handleSemanticSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedRepoId || !commitSha.trim() || !searchQuery.trim()) {
      showToast({
        title: "Missing search input",
        description: "Provide commit SHA (or load architecture first) and search query.",
        variant: "warning",
      });
      return;
    }

    setSearching(true);
    try {
      const res = await intelligenceService.semanticSearch({
        repository_id: selectedRepoId,
        commit_sha: commitSha.trim(),
        query: searchQuery.trim(),
        top_k: 8,
      });
      setSearchResults(res.results);
    } catch (err) {
      showToast({
        title: "Semantic search failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setSearching(false);
    }
  };

  const handleToggleMemory = async () => {
    if (!selectedRepoId) return;
    try {
      const updated = await memoryService.updateSettings(
        selectedRepoId,
        !memoryEnabled,
      );
      setMemoryEnabled(updated.memory_enabled);
      showToast({
        title: updated.memory_enabled
          ? "Review memory enabled"
          : "Review memory disabled",
        description: updated.full_name,
        variant: "info",
      });
    } catch (err) {
      showToast({
        title: "Failed to update settings",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleUpdateMemoryStatus = async (
    memoryId: number,
    status: "open" | "dismissed" | "accepted" | "addressed",
  ) => {
    if (!selectedRepoId) return;
    try {
      await memoryService.updateItemStatus(selectedRepoId, memoryId, status);
      await loadMemories();
    } catch (err) {
      showToast({
        title: "Failed to update memory status",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleDeleteMemory = async (memoryId: number) => {
    if (!selectedRepoId) return;
    try {
      await memoryService.deleteItem(selectedRepoId, memoryId);
      await loadMemories();
    } catch (err) {
      showToast({
        title: "Failed to delete memory item",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleClearMemory = async () => {
    if (!selectedRepoId) return;
    try {
      const res = await memoryService.clearRepositoryMemory(selectedRepoId);
      setConfirmClearOpen(false);
      showToast({
        title: "Repository memory cleared",
        description: res.message,
        variant: "success",
      });
      await loadMemories();
    } catch (err) {
      showToast({
        title: "Failed to clear memory",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  if (loadingRepos) {
    return <LoadingState message="Loading repository intelligence..." />;
  }

  if (error) {
    return <ErrorBanner message={error} />;
  }

  if (repos.length === 0) {
    return (
      <EmptyState
        title="No registered repositories"
        description="Register a repository first to inspect architecture, run semantic search, or manage review memory."
      />
    );
  }

  return (
    <div className="space-y-6">
      <Card
        title="Repository Context & Intelligence Controls"
        subtitle="Inspect architecture, semantic RAG search, cross-file dependencies, and persistent review memory"
      >
        <div className="grid grid-cols-1 gap-4 md:grid-cols-4">
          <div className="md:col-span-2">
            <label
              htmlFor="intel-repo-select"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Repository
            </label>
            <select
              id="intel-repo-select"
              value={selectedRepoId ?? ""}
              onChange={(e) => {
                setSelectedRepoId(Number(e.target.value));
                setArchitecture(null);
                setCrossFileResult(null);
              }}
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
              {repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.full_name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="intel-branch-input"
              className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
            >
              Branch
            </label>
            <input
              id="intel-branch-input"
              type="text"
              value={branch}
              onChange={(e) => setBranch(e.target.value)}
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            />
          </div>

          <div className="flex items-end gap-2">
            <button
              type="button"
              onClick={handleLoadArchitecture}
              disabled={loadingArch}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <Layers className="h-3.5 w-3.5" />
              {loadingArch ? "Analyzing..." : "Architecture"}
            </button>
            {canRunCrossFile && (
            <button
              type="button"
              onClick={handleRunCrossFile}
              disabled={loadingCrossFile}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800 disabled:opacity-50"
            >
              <GitFork className="h-3.5 w-3.5" />
              {loadingCrossFile ? "Scanning..." : "Cross-File"}
            </button>
            )}
          </div>
        </div>
      </Card>

      {architecture && (
        <Card
          title={`Architecture · ${architecture.full_name}`}
          subtitle={`${architecture.conventions.architectural_pattern} · ${architecture.dependency_edges_count} internal dependency edge(s)`}
        >
          <p className="text-sm text-slate-700 dark:text-slate-300">
            {architecture.architecture_summary}
          </p>
          <div className="mt-4 flex flex-wrap gap-2">
            {architecture.frameworks.map((fw) => (
              <span
                key={fw}
                className="rounded-md bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 dark:bg-sky-500/15 dark:text-sky-300"
              >
                {fw}
              </span>
            ))}
          </div>
        </Card>
      )}

      {crossFileResult && (
        <Card
          title="Cross-File Analysis Results"
          subtitle={`${crossFileResult.cross_file_findings.length} defect(s) · ${crossFileResult.codebase_recommendations.length} recommendation(s) across ${crossFileResult.analyzed_relationships} dependency edge(s)`}
        >
          {crossFileResult.cross_file_findings.length === 0 ? (
            <p className="text-xs text-slate-500">
              No cross-file contract or security taint defects detected.
            </p>
          ) : (
            <div className="space-y-3">
              {crossFileResult.cross_file_findings.map((f, idx) => (
                <div
                  key={`${f.file_path}-${idx}`}
                  className="rounded-lg border border-slate-200 p-3 text-xs dark:border-slate-800"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <SeverityBadge severity={f.severity} />
                      <span className="font-semibold text-slate-900 dark:text-slate-100">
                        {f.title}
                      </span>
                    </div>
                    <code className="font-mono text-slate-500">
                      {f.file_path}
                      {f.line ? `:${f.line}` : ""}
                    </code>
                  </div>
                  <p className="mt-1 text-slate-600 dark:text-slate-300">
                    {f.description}
                  </p>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      <Card
        title="Semantic Code Search (RAG)"
        subtitle="Commit-isolated vector + dependency search across indexed code chunks"
      >
        <form
          onSubmit={handleSemanticSearch}
          className="grid grid-cols-1 gap-3 md:grid-cols-4"
        >
          <input
            type="text"
            value={commitSha}
            onChange={(e) => setCommitSha(e.target.value)}
            placeholder="Commit SHA"
            className="rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search functions, auth checks, SQL queries..."
            className="md:col-span-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
          <button
            type="submit"
            disabled={searching}
            className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
          >
            <Search className="h-3.5 w-3.5" />
            {searching ? "Searching..." : "Search Code"}
          </button>
        </form>

        {searchResults.length > 0 && (
          <div className="mt-4 space-y-3">
            {searchResults.map((chunk, idx) => (
              <div
                key={`${chunk.file_path}-${chunk.start_line}-${idx}`}
                className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <code className="font-mono font-semibold text-sky-600 dark:text-sky-400">
                    {chunk.file_path}:{chunk.start_line}-{chunk.end_line}
                  </code>
                  <span className="text-slate-500">
                    Score: {chunk.score.toFixed(3)}
                    {chunk.function_name ? ` · ${chunk.function_name}()` : ""}
                  </span>
                </div>
                <pre className="mt-2 overflow-x-auto rounded bg-slate-950 p-2.5 font-mono text-[11px] text-slate-100">
                  <code>{chunk.content}</code>
                </pre>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card
        title="Review Memory Controls"
        subtitle={`${memoryTotal} stored finding record(s) · Recurring issues are revalidated against each new commit`}
        action={
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter memory by status"
              value={memoryStatusFilter}
              onChange={(e) => setMemoryStatusFilter(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-800"
            >
              <option value="">All Statuses</option>
              <option value="open">open</option>
              <option value="recurring">recurring</option>
              <option value="addressed">addressed</option>
              <option value="dismissed">dismissed</option>
              <option value="accepted">accepted</option>
            </select>
            {canWriteMemory && (
              <button
                type="button"
                onClick={handleToggleMemory}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium ${
                  memoryEnabled
                    ? "bg-emerald-600 text-white hover:bg-emerald-500"
                    : "bg-slate-200 text-slate-800 dark:bg-slate-700 dark:text-slate-200"
                }`}
              >
                <Brain className="h-3.5 w-3.5" />
                {memoryEnabled ? "Memory Enabled" : "Memory Disabled"}
              </button>
            )}
            {canClearMemory && (
              <button
                type="button"
                onClick={() => setConfirmClearOpen(true)}
                disabled={memoryTotal === 0}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50 dark:border-rose-800 dark:text-rose-400 dark:hover:bg-rose-950/30"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Clear Memory
              </button>
            )}
          </div>
        }
      >
        {!canWriteMemory && (
          <div className="mb-3">
            <ReadOnlyViewerBanner
              role={selectedRepoRole}
              message="Read-only intelligence view: only Developers and Owners can modify memory items or run scans."
            />
          </div>
        )}
        {loadingMemory ? (
          <LoadingState message="Loading review memory..." />
        ) : memories.length === 0 ? (
          <EmptyState
            title="No review memory records"
            description="Review memory is populated automatically as reviews complete while memory is enabled."
          />
        ) : (
          <div className="space-y-3">
            {memories.map((item) => (
              <div
                key={item.id}
                className="rounded-xl border border-slate-200 p-4 dark:border-slate-800"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <SeverityBadge severity={item.severity} />
                      <StatusBadge status={item.status} />
                      {item.is_recurring && (
                        <span className="rounded bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">
                          Seen {item.occurrence_count}x
                        </span>
                      )}
                      <span className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                        {item.title}
                      </span>
                    </div>
                    <p className="font-mono text-xs text-slate-500">
                      {item.file_path}
                      {item.line !== null ? `:${item.line}` : ""} · Last seen{" "}
                      {formatDateTime(item.last_seen_at)}
                    </p>
                  </div>

                  {canWriteMemory && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() =>
                        void handleUpdateMemoryStatus(item.id, "addressed")
                      }
                      title="Mark Addressed"
                      className="inline-flex items-center gap-1 rounded border border-emerald-200 px-2 py-1 text-[11px] text-emerald-700 hover:bg-emerald-50 dark:border-emerald-800 dark:text-emerald-300"
                    >
                      <CheckCircle2 className="h-3 w-3" />
                      Addressed
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void handleUpdateMemoryStatus(item.id, "dismissed")
                      }
                      title="Dismiss Finding"
                      className="inline-flex items-center gap-1 rounded border border-slate-200 px-2 py-1 text-[11px] text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300"
                    >
                      <XCircle className="h-3 w-3" />
                      Dismiss
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleDeleteMemory(item.id)}
                      title="Delete Record"
                      className="inline-flex items-center gap-1 rounded border border-rose-200 px-2 py-1 text-[11px] text-rose-600 hover:bg-rose-50 dark:border-rose-800 dark:text-rose-400"
                    >
                      <Trash2 className="h-3 w-3" />
                      Delete
                    </button>
                  </div>
                  )}
                </div>
                <p className="mt-2 text-xs text-slate-700 dark:text-slate-300">
                  {item.description}
                </p>
              </div>
            ))}
          </div>
        )}
      </Card>

      <ConfirmDialog
        open={confirmClearOpen}
        title="Clear Repository Review Memory?"
        description="This permanently deletes all stored finding memory records for the selected repository. Historical reviews in Review History are preserved."
        confirmLabel="Clear All Memory"
        onCancel={() => setConfirmClearOpen(false)}
        onConfirm={() => void handleClearMemory()}
      />
    </div>
  );
}
