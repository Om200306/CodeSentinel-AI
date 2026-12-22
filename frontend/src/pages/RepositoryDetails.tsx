import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  Archive,
  ArrowLeft,
  ArrowRightLeft,
  Copy,
  MailPlus,
  RefreshCw,
  Save,
  Trash2,
  UserMinus,
} from "lucide-react";
import { auditService } from "@/api/auditService";
import { getApiErrorMessage } from "@/api/axios";
import { repositoryService } from "@/api/repositoryService";
import { Card } from "@/components/common/Card";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useTenant } from "@/context/TenantContext";
import { useToast } from "@/context/ToastContext";
import type {
  AuditLogItem,
  InvitationItem,
  RepositoryDetailResponse,
  RepositoryMemberItem,
} from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

export function RepositoryDetails() {
  const { repoId } = useParams<{ repoId: string }>();
  const numericRepoId = Number(repoId);
  const navigate = useNavigate();
  const { refreshTenantData, setActiveRepoId } = useTenant();
  const { showToast } = useToast();

  const [repo, setRepo] = useState<RepositoryDetailResponse | null>(null);
  const [members, setMembers] = useState<RepositoryMemberItem[]>([]);
  const [invitations, setInvitations] = useState<InvitationItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Settings form
  const [memoryEnabled, setMemoryEnabled] = useState(true);
  const [allowDevPublish, setAllowDevPublish] = useState(false);
  const [autoReviewPrs, setAutoReviewPrs] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);

  // Invite form
  const [inviteRole, setInviteRole] = useState<"developer" | "viewer">("developer");
  const [inviteTarget, setInviteTarget] = useState("");
  const [sendingInvite, setSendingInvite] = useState(false);
  const [lastInviteUrl, setLastInviteUrl] = useState<string | null>(null);

  // Ownership transfer form
  const [newOwnerUserId, setNewOwnerUserId] = useState<string>("");
  const [previousOwnerNewRole, setPreviousOwnerNewRole] = useState<"developer" | "viewer">(
    "developer",
  );
  const [transferring, setTransferring] = useState(false);

  const isOwner = repo?.my_role === "owner";
  const canViewMembers = repo?.my_role === "owner" || repo?.my_role === "developer";

  const loadWorkspace = useCallback(async () => {
    if (!Number.isInteger(numericRepoId) || numericRepoId <= 0) {
      setError("Invalid repository ID.");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    setActiveRepoId(numericRepoId);
    try {
      const detail = await repositoryService.getRepositoryDetail(numericRepoId);
      setRepo(detail);
      setMemoryEnabled(Boolean(detail.memory_enabled));
      setAllowDevPublish(Boolean(detail.settings?.allow_developer_pr_publish));
      setAutoReviewPrs(Boolean(detail.settings?.auto_review_prs));

      if (detail.my_role === "owner" || detail.my_role === "developer") {
        const memRes = await repositoryService.listMembers(numericRepoId, 100, 0);
        setMembers(memRes.items);
        const candidates = memRes.items.filter((m) => m.role !== "owner");
        if (candidates.length > 0 && !newOwnerUserId) {
          setNewOwnerUserId(String(candidates[0].user_id));
        }
      } else {
        setMembers([]);
      }

      if (detail.my_role === "owner") {
        const [invRes, auditRes] = await Promise.all([
          repositoryService.listInvitations(numericRepoId, 50, 0),
          auditService.listRepositoryAuditLogs(numericRepoId, { limit: 25 }),
        ]);
        setInvitations(invRes.items);
        setAuditLogs(auditRes.items);
      } else {
        setInvitations([]);
        setAuditLogs([]);
      }
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [newOwnerUserId, numericRepoId, setActiveRepoId]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!repo) return;
    setSavingSettings(true);
    try {
      const updated = await repositoryService.updateSettings(repo.id, {
        memory_enabled: memoryEnabled,
        allow_developer_pr_publish: allowDevPublish,
        auto_review_prs: autoReviewPrs,
      });
      setRepo(updated);
      showToast({
        title: "Repository settings saved",
        description: `Updated policy for ${updated.full_name}.`,
        variant: "success",
      });
      await refreshTenantData();
    } catch (err) {
      showToast({
        title: "Settings update failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setSavingSettings(false);
    }
  };

  const handleSendInvitation = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!repo || !inviteTarget.trim()) return;
    const raw = inviteTarget.trim();
    const payload = raw.includes("@") && !raw.startsWith("@")
      ? { role: inviteRole, email: raw }
      : { role: inviteRole, github_username: raw.replace(/^@/, "") };

    setSendingInvite(true);
    try {
      const created = await repositoryService.createInvitation(repo.id, payload);
      setLastInviteUrl(created.invitation_url ?? null);
      setInviteTarget("");
      showToast({
        title: "Invitation created",
        description: `Invited ${created.invited_github_username || created.invited_email} as ${created.role}.`,
        variant: "success",
      });
      await loadWorkspace();
    } catch (err) {
      showToast({
        title: "Invitation failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setSendingInvite(false);
    }
  };

  const handleRoleChange = async (userId: number, role: "developer" | "viewer") => {
    if (!repo) return;
    try {
      await repositoryService.updateMemberRole(repo.id, userId, role);
      showToast({
        title: "Member role updated",
        description: `Role changed to ${role}.`,
        variant: "success",
      });
      await loadWorkspace();
    } catch (err) {
      showToast({
        title: "Role update failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleRemoveMember = async (member: RepositoryMemberItem) => {
    if (!repo) return;
    try {
      await repositoryService.removeMember(repo.id, member.user_id);
      showToast({
        title: "Member removed",
        description: `@${member.username} was removed from ${repo.full_name}.`,
        variant: "success",
      });
      await loadWorkspace();
    } catch (err) {
      showToast({
        title: "Member removal failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleTransferOwnership = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!repo || !newOwnerUserId) return;
    setTransferring(true);
    try {
      await repositoryService.transferOwnership(repo.id, {
        new_owner_user_id: Number(newOwnerUserId),
        previous_owner_new_role: previousOwnerNewRole,
      });
      showToast({
        title: "Ownership transferred",
        description: `Repository ownership transferred. Your new role is ${previousOwnerNewRole}.`,
        variant: "success",
      });
      await Promise.all([loadWorkspace(), refreshTenantData()]);
    } catch (err) {
      showToast({
        title: "Ownership transfer failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setTransferring(false);
    }
  };

  const handleArchive = async () => {
    if (!repo) return;
    try {
      await repositoryService.archiveRepository(repo.id);
      showToast({
        title: "Repository archived",
        description: `${repo.full_name} is now read-only.`,
        variant: "success",
      });
      await Promise.all([loadWorkspace(), refreshTenantData()]);
    } catch (err) {
      showToast({
        title: "Archive failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleDisconnect = async () => {
    if (!repo) return;
    try {
      await repositoryService.disconnectRepository(repo.id);
      showToast({
        title: "Repository disconnected",
        description: `${repo.full_name} was disconnected from the organization.`,
        variant: "success",
      });
      await refreshTenantData();
      navigate("/repositories", { replace: true });
    } catch (err) {
      showToast({
        title: "Disconnect failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  if (loading) {
    return <LoadingState message="Loading repository workspace..." />;
  }

  if (error || !repo) {
    return (
      <div className="space-y-4">
        <Link
          to="/repositories"
          className="inline-flex items-center gap-1.5 text-sm text-sky-600 hover:underline dark:text-sky-400"
        >
          <ArrowLeft className="h-4 w-4" />
          Back to Repositories
        </Link>
        <ErrorBanner
          message={error || "Repository not found."}
          onRetry={() => void loadWorkspace()}
        />
      </div>
    );
  }

  const transferCandidates = members.filter((m) => m.role !== "owner");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <Link
            to="/repositories"
            className="inline-flex items-center gap-1 text-xs font-medium text-sky-600 hover:underline dark:text-sky-400"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Repositories
          </Link>
          <div className="mt-1 flex flex-wrap items-center gap-2.5">
            <h2 className="text-lg font-bold text-slate-900 dark:text-slate-100">
              {repo.full_name}
            </h2>
            <span className="rounded bg-sky-500/15 px-2 py-0.5 text-xs font-semibold uppercase text-sky-700 dark:text-sky-300">
              {repo.my_role}
            </span>
            <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-medium uppercase text-slate-700 dark:bg-slate-800 dark:text-slate-300">
              {repo.status}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
            Organization: {repo.organization_name || `#${repo.organization_id}`} ·{" "}
            {repo.github_installation_id
              ? `GitHub App Installation #${repo.github_installation_id}`
              : "User OAuth Scoped"}
          </p>
        </div>

        <button
          type="button"
          onClick={() => void loadWorkspace()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {canViewMembers && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card title="Repository Members" subtitle={`${members.length} assigned users`}>
            <div className="space-y-2.5">
              {members.map((m) => (
                <div
                  key={m.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800"
                >
                  <div>
                    <p className="font-semibold text-slate-900 dark:text-slate-100">
                      @{m.username}
                    </p>
                    {m.email && (
                      <p className="text-xs text-slate-500 dark:text-slate-400">{m.email}</p>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {isOwner && m.role !== "owner" ? (
                      <>
                        <select
                          aria-label={`Role for ${m.username}`}
                          value={m.role}
                          onChange={(e) =>
                            void handleRoleChange(m.user_id, e.target.value as "developer" | "viewer")
                          }
                          className="rounded border border-slate-200 bg-white px-2 py-1 text-xs dark:border-slate-700 dark:bg-slate-950"
                        >
                          <option value="developer">developer</option>
                          <option value="viewer">viewer</option>
                        </select>
                        <button
                          type="button"
                          onClick={() => void handleRemoveMember(m)}
                          aria-label={`Remove ${m.username}`}
                          className="rounded p-1.5 text-rose-600 hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/40"
                        >
                          <UserMinus className="h-4 w-4" />
                        </button>
                      </>
                    ) : (
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-medium uppercase text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {m.role}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </Card>

          {isOwner && (
            <Card
              title="Invite Developer or Viewer"
              subtitle="Invite by GitHub username or verified email address"
            >
              <form onSubmit={handleSendInvitation} className="space-y-3">
                <div className="flex flex-col gap-3 sm:flex-row">
                  <input
                    type="text"
                    value={inviteTarget}
                    onChange={(e) => setInviteTarget(e.target.value)}
                    placeholder="GitHub username or email@company.com"
                    className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                  />
                  <select
                    value={inviteRole}
                    onChange={(e) => setInviteRole(e.target.value as "developer" | "viewer")}
                    className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                  >
                    <option value="developer">Developer</option>
                    <option value="viewer">Viewer</option>
                  </select>
                </div>
                <button
                  type="submit"
                  disabled={sendingInvite}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-60"
                >
                  <MailPlus className="h-4 w-4" />
                  {sendingInvite ? "Sending..." : "Create Invitation"}
                </button>
              </form>

              {lastInviteUrl && (
                <div className="mt-4 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs dark:border-emerald-900/50 dark:bg-emerald-950/40">
                  <p className="font-semibold text-emerald-800 dark:text-emerald-300">
                    Secure One-Time Invitation Link
                  </p>
                  <div className="mt-1.5 flex items-center gap-2">
                    <code className="flex-1 truncate text-[11px]">{lastInviteUrl}</code>
                    <button
                      type="button"
                      onClick={() => {
                        void navigator.clipboard?.writeText(lastInviteUrl);
                        showToast({ title: "Copied invite link", variant: "success" });
                      }}
                      className="inline-flex items-center gap-1 rounded border border-emerald-300 px-2 py-1 text-emerald-800 dark:border-emerald-800 dark:text-emerald-200"
                    >
                      <Copy className="h-3 w-3" />
                      Copy
                    </button>
                  </div>
                </div>
              )}

              {invitations.length > 0 && (
                <div className="mt-5 space-y-2 border-t border-slate-200 pt-4 dark:border-slate-800">
                  <p className="text-xs font-semibold text-slate-700 dark:text-slate-300">
                    Recent Invitations
                  </p>
                  {invitations.map((inv) => (
                    <div
                      key={inv.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                    >
                      <div>
                        <p className="font-medium text-slate-900 dark:text-slate-100">
                          {inv.invited_github_username
                            ? `@${inv.invited_github_username}`
                            : inv.invited_email}{" "}
                          · <span className="uppercase">{inv.role}</span>
                        </p>
                        <p className="text-slate-500 dark:text-slate-400">
                          Status: {inv.status} · Expires {formatDateTime(inv.expires_at)}
                        </p>
                      </div>
                      {inv.status === "pending" && (
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={async () => {
                              const resent = await repositoryService.resendInvitation(repo.id, inv.id);
                              setLastInviteUrl(resent.invitation_url ?? null);
                              showToast({ title: "Invitation resent", variant: "success" });
                              await loadWorkspace();
                            }}
                            className="rounded border border-slate-200 px-2 py-1 hover:bg-slate-100 dark:border-slate-700"
                          >
                            Resend
                          </button>
                          <button
                            type="button"
                            onClick={async () => {
                              await repositoryService.cancelInvitation(repo.id, inv.id);
                              showToast({ title: "Invitation cancelled", variant: "success" });
                              await loadWorkspace();
                            }}
                            className="rounded border border-rose-200 px-2 py-1 text-rose-600 hover:bg-rose-50 dark:border-rose-900/50 dark:text-rose-400"
                          >
                            Cancel
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </Card>
          )}
        </div>
      )}

      {isOwner && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card title="Repository Settings" subtitle="Owner-controlled review and PR policies">
            <form onSubmit={handleSaveSettings} className="space-y-4 text-sm">
              <label className="flex items-center justify-between gap-3">
                <span>Enable Repository Review Memory</span>
                <input
                  type="checkbox"
                  checked={memoryEnabled}
                  onChange={(e) => setMemoryEnabled(e.target.checked)}
                />
              </label>
              <label className="flex items-center justify-between gap-3">
                <span>Allow Developers to Publish PR Reviews</span>
                <input
                  type="checkbox"
                  checked={allowDevPublish}
                  onChange={(e) => setAllowDevPublish(e.target.checked)}
                />
              </label>
              <label className="flex items-center justify-between gap-3">
                <span>Auto-Trigger Reviews on GitHub PR Webhooks</span>
                <input
                  type="checkbox"
                  checked={autoReviewPrs}
                  onChange={(e) => setAutoReviewPrs(e.target.checked)}
                />
              </label>
              <button
                type="submit"
                disabled={savingSettings}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-60"
              >
                <Save className="h-4 w-4" />
                {savingSettings ? "Saving..." : "Save Settings"}
              </button>
            </form>
          </Card>

          <Card
            title="Ownership Transfer & Lifecycle"
            subtitle="Securely transfer ownership or archive/disconnect this repository"
          >
            <form onSubmit={handleTransferOwnership} className="space-y-3">
              {transferCandidates.length === 0 ? (
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Invite and onboard at least one Developer or Viewer before transferring ownership.
                </p>
              ) : (
                <>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <select
                      value={newOwnerUserId}
                      onChange={(e) => setNewOwnerUserId(e.target.value)}
                      className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                    >
                      {transferCandidates.map((c) => (
                        <option key={c.user_id} value={c.user_id}>
                          @{c.username} ({c.role})
                        </option>
                      ))}
                    </select>
                    <select
                      value={previousOwnerNewRole}
                      onChange={(e) =>
                        setPreviousOwnerNewRole(e.target.value as "developer" | "viewer")
                      }
                      className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                    >
                      <option value="developer">Keep me as Developer</option>
                      <option value="viewer">Keep me as Viewer</option>
                    </select>
                  </div>
                  <button
                    type="submit"
                    disabled={transferring}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-4 py-2 text-sm font-medium text-white hover:bg-amber-500 disabled:opacity-60"
                  >
                    <ArrowRightLeft className="h-4 w-4" />
                    {transferring ? "Transferring..." : "Transfer Ownership"}
                  </button>
                </>
              )}
            </form>

            <div className="mt-5 flex flex-wrap gap-3 border-t border-slate-200 pt-4 dark:border-slate-800">
              {repo.status === "active" && (
                <button
                  type="button"
                  onClick={() => void handleArchive()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 px-3 py-1.5 text-xs font-medium text-amber-700 hover:bg-amber-50 dark:border-amber-800 dark:text-amber-300"
                >
                  <Archive className="h-3.5 w-3.5" />
                  Archive Repository
                </button>
              )}
              <button
                type="button"
                onClick={() => void handleDisconnect()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50 dark:border-rose-800 dark:text-rose-300"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Disconnect Repository
              </button>
            </div>
          </Card>
        </div>
      )}

      {isOwner && (
        <Card
          title="Repository Audit Activity"
          subtitle="Immutable trail of settings, membership, invitation, and PR publish actions"
        >
          {auditLogs.length === 0 ? (
            <p className="text-xs text-slate-500 dark:text-slate-400">
              No repository audit events recorded yet.
            </p>
          ) : (
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {auditLogs.map((entry) => (
                <div
                  key={entry.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                >
                  <div>
                    <span className="font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {entry.action}
                    </span>{" "}
                    <span className="text-slate-500 dark:text-slate-400">
                      by {entry.actor_username ? `@${entry.actor_username}` : "system"} ·{" "}
                      {entry.target_type} #{entry.target_id}
                    </span>
                  </div>
                  <span className="text-slate-400">{formatDateTime(entry.created_at)}</span>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
