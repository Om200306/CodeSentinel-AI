import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Building2,
  FolderGit2,
  Link2,
  Plus,
  RefreshCw,
  Shield,
  UserCheck,
  Users,
} from "lucide-react";
import { auditService } from "@/api/auditService";
import { getApiErrorMessage } from "@/api/axios";
import { organizationService } from "@/api/organizationService";
import { repositoryService } from "@/api/repositoryService";
import { CreateOrgAdminModal } from "@/components/admin/CreateOrgAdminModal";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useAuth } from "@/context/AuthContext";
import { useTenant } from "@/context/TenantContext";
import { useToast } from "@/context/ToastContext";
import type {
  AdminUserItem,
  AuditLogItem,
  GitHubInstallationRepoItem,
  GitHubInstallationResponse,
  OrganizationDetailResponse,
  OrganizationItem,
  OrganizationMemberItem,
  OrganizationRepositoryItem,
  SecurityReadinessResponse,
} from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

function slugifyOrgName(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .replace(/--+/g, "-")
    .slice(0, 100);
}

export function Organizations() {
  const { user } = useAuth();
  const {
    organizations,
    activeOrgId,
    setActiveOrgId,
    isSuperAdmin,
    refreshTenantData,
  } = useTenant();
  const { showToast } = useToast();

  const [detail, setDetail] = useState<OrganizationDetailResponse | null>(null);
  const [members, setMembers] = useState<OrganizationMemberItem[]>([]);
  const [orgRepos, setOrgRepos] = useState<OrganizationRepositoryItem[]>([]);
  const [installations, setInstallations] = useState<GitHubInstallationResponse[]>([]);
  const [selectedInstallRepos, setSelectedInstallRepos] = useState<GitHubInstallationRepoItem[]>([]);
  const [selectedInstallPk, setSelectedInstallPk] = useState<number | null>(null);
  const [loadingOrg, setLoadingOrg] = useState(false);
  const [orgError, setOrgError] = useState<string | null>(null);

  // GitHub App link state
  const [installIdInput, setInstallIdInput] = useState("");
  const [linkingInstall, setLinkingInstall] = useState(false);

  // Connect repo form
  const [connectOwner, setConnectOwner] = useState("");
  const [connectRepoName, setConnectRepoName] = useState("");
  const [connectOwnerUsername, setConnectOwnerUsername] = useState("");
  const [connectInstallPk, setConnectInstallPk] = useState<string>("");
  const [connectingRepo, setConnectingRepo] = useState(false);

  // Super Admin platform state
  const [adminOrgs, setAdminOrgs] = useState<OrganizationItem[]>([]);
  const [adminUsers, setAdminUsers] = useState<AdminUserItem[]>([]);
  const [loadingAdmin, setLoadingAdmin] = useState(false);
  const [newOrgName, setNewOrgName] = useState("");
  const [newOrgSlug, setNewOrgSlug] = useState("");
  const [creatingOrg, setCreatingOrg] = useState(false);

  // Super Admin assign initial owner form
  const [assignOrgId, setAssignOrgId] = useState<string>("");
  const [assignRepoId, setAssignRepoId] = useState("");
  const [assignOwnerUsername, setAssignOwnerUsername] = useState("");
  const [assigningOwner, setAssigningOwner] = useState(false);
  const [showCreateOrgAdmin, setShowCreateOrgAdmin] = useState(false);

  // Audit & Security state
  const [orgAuditLogs, setOrgAuditLogs] = useState<AuditLogItem[]>([]);
  const [adminAuditLogs, setAdminAuditLogs] = useState<AuditLogItem[]>([]);
  const [auditActionFilter, setAuditActionFilter] = useState("");
  const [securityReadiness, setSecurityReadiness] = useState<SecurityReadinessResponse | null>(
    null,
  );

  const isPasskeySession = user?.auth_method === "passkey";
  const canManageInstallations =
    isSuperAdmin || detail?.my_org_role === "org_admin";

  const loadActiveOrganization = useCallback(async () => {
    if (!activeOrgId) {
      setDetail(null);
      setMembers([]);
      setOrgRepos([]);
      setInstallations([]);
      return;
    }
    setLoadingOrg(true);
    setOrgError(null);
    try {
      const [detailRes, membersRes, reposRes] = await Promise.all([
        organizationService.getOrganizationDetail(activeOrgId),
        organizationService.listOrgMembers(activeOrgId, 50, 0),
        organizationService.listOrgRepositories(activeOrgId, 50, 0),
      ]);
      setDetail(detailRes);
      setMembers(membersRes.items);
      setOrgRepos(reposRes.items);

      if (isSuperAdmin || detailRes.my_org_role === "org_admin") {
        try {
          const [instList, orgAuditRes] = await Promise.all([
            organizationService.listGitHubInstallations(activeOrgId),
            auditService.listOrganizationAuditLogs(activeOrgId, { limit: 25 }),
          ]);
          setInstallations(instList);
          setOrgAuditLogs(orgAuditRes.items);
          setConnectInstallPk((prev) => {
            if (prev && instList.some((inst) => String(inst.id) === prev)) {
              return prev;
            }
            if (isPasskeySession) {
              const firstActive = instList.find((inst) => inst.status === "active") ?? instList[0];
              return firstActive ? String(firstActive.id) : "";
            }
            return "";
          });
        } catch {
          setInstallations([]);
          setOrgAuditLogs([]);
          setConnectInstallPk("");
        }
      } else {
        setInstallations([]);
        setOrgAuditLogs([]);
        setConnectInstallPk("");
      }
    } catch (err) {
      setOrgError(getApiErrorMessage(err));
    } finally {
      setLoadingOrg(false);
    }
  }, [activeOrgId, isSuperAdmin, isPasskeySession]);

  const loadAdminConsole = useCallback(async () => {
    if (!isSuperAdmin) return;
    setLoadingAdmin(true);
    try {
      const [orgsRes, usersRes, auditRes, readinessRes] = await Promise.all([
        organizationService.adminListOrganizations(100, 0),
        organizationService.adminListUsers(100, 0),
        auditService.listAdminAuditLogs({
          action: auditActionFilter.trim() || undefined,
          limit: 40,
        }),
        auditService.getSecurityReadiness(),
      ]);
      setAdminOrgs(orgsRes.items);
      setAdminUsers(usersRes.items);
      setAdminAuditLogs(auditRes.items);
      setSecurityReadiness(readinessRes);
      if (!assignOrgId && orgsRes.items.length > 0) {
        setAssignOrgId(String(orgsRes.items[0].id));
      }
    } catch (err) {
      showToast({
        title: "Failed to load admin console",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setLoadingAdmin(false);
    }
  }, [assignOrgId, auditActionFilter, isSuperAdmin, showToast]);

  useEffect(() => {
    void loadActiveOrganization();
  }, [loadActiveOrganization]);

  useEffect(() => {
    void loadAdminConsole();
  }, [loadAdminConsole]);

  const handleOpenGitHubSetupUrl = async () => {
    if (!activeOrgId) return;
    try {
      const { setup_url } = await organizationService.getGitHubSetupUrl(activeOrgId);
      window.open(setup_url, "_blank", "noopener,noreferrer");
    } catch (err) {
      showToast({
        title: "Setup URL unavailable",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleLinkInstallation = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeOrgId) return;
    const parsedId = Number(installIdInput.trim());
    if (!Number.isInteger(parsedId) || parsedId <= 0) {
      showToast({
        title: "Invalid installation ID",
        description: "Enter a positive numeric GitHub App installation ID.",
        variant: "warning",
      });
      return;
    }
    setLinkingInstall(true);
    try {
      await organizationService.linkGitHubInstallation(activeOrgId, parsedId);
      showToast({
        title: "GitHub App linked",
        description: `Installation #${parsedId} linked to organization.`,
        variant: "success",
      });
      setInstallIdInput("");
      await loadActiveOrganization();
    } catch (err) {
      showToast({
        title: "Installation link failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setLinkingInstall(false);
    }
  };

  const handleInspectInstallationRepos = async (installationPk: number) => {
    if (!activeOrgId) return;
    setSelectedInstallPk(installationPk);
    try {
      const items = await organizationService.listInstallationRepositories(
        activeOrgId,
        installationPk,
      );
      setSelectedInstallRepos(items);
    } catch (err) {
      showToast({
        title: "Could not load installation repositories",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleConnectRepo = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeOrgId || !connectOwner.trim() || !connectRepoName.trim()) return;
    if (isPasskeySession && !connectInstallPk) {
      showToast({
        title: "GitHub App installation required",
        description:
          "Link and select a GitHub App installation for this organization before connecting a repository.",
        variant: "warning",
      });
      return;
    }
    setConnectingRepo(true);
    try {
      const payload = {
        owner: connectOwner.trim(),
        repo_name: connectRepoName.trim(),
        ...(connectOwnerUsername.trim()
          ? { initial_owner_github_username: connectOwnerUsername.trim() }
          : {}),
        ...(connectInstallPk ? { github_installation_id: Number(connectInstallPk) } : {}),
      };
      const created = isSuperAdmin
        ? await organizationService.adminConnectRepository(activeOrgId, payload)
        : await repositoryService.connectToOrganization(activeOrgId, payload);
      showToast({
        title: "Repository connected",
        description: `${created.full_name} added to organization.`,
        variant: "success",
      });
      setConnectOwner("");
      setConnectRepoName("");
      setConnectOwnerUsername("");
      await Promise.all([loadActiveOrganization(), refreshTenantData()]);
    } catch (err) {
      showToast({
        title: "Repository connection failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setConnectingRepo(false);
    }
  };

  const handleCreateOrganization = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newOrgName.trim();
    const slug = (newOrgSlug.trim() || slugifyOrgName(name)).toLowerCase();
    if (name.length < 2 || slug.length < 3) {
      showToast({
        title: "Invalid organization",
        description: "Provide a valid organization name and URL slug.",
        variant: "warning",
      });
      return;
    }
    setCreatingOrg(true);
    try {
      const org = await organizationService.adminCreateOrganization({ name, slug });
      showToast({
        title: "Organization created",
        description: `${org.name} (${org.slug}) is active.`,
        variant: "success",
      });
      setNewOrgName("");
      setNewOrgSlug("");
      await Promise.all([loadAdminConsole(), refreshTenantData()]);
      setActiveOrgId(org.id);
    } catch (err) {
      showToast({
        title: "Organization creation failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setCreatingOrg(false);
    }
  };

  const handleToggleOrgStatus = async (org: OrganizationItem) => {
    const nextStatus = org.status === "active" ? "suspended" : "active";
    try {
      await organizationService.adminUpdateOrganizationStatus(org.id, nextStatus);
      showToast({
        title: `Organization ${nextStatus}`,
        description: `${org.name} is now ${nextStatus}.`,
        variant: "success",
      });
      await Promise.all([loadAdminConsole(), refreshTenantData(), loadActiveOrganization()]);
    } catch (err) {
      showToast({
        title: "Status update failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleAssignInitialOwner = async (e: React.FormEvent) => {
    e.preventDefault();
    const orgId = Number(assignOrgId);
    const repoId = Number(assignRepoId);
    if (!Number.isInteger(orgId) || !Number.isInteger(repoId) || !assignOwnerUsername.trim()) {
      showToast({
        title: "Missing assignment fields",
        description: "Select organization, enter repository ID, and enter GitHub username.",
        variant: "warning",
      });
      return;
    }
    setAssigningOwner(true);
    try {
      const updated = await organizationService.adminAssignRepositoryOwner(orgId, repoId, {
        github_username: assignOwnerUsername.trim(),
        previous_owner_new_role: "developer",
      });
      showToast({
        title: "Repository owner assigned",
        description: `@${updated.username} is now Owner of repository #${repoId}.`,
        variant: "success",
      });
      setAssignRepoId("");
      setAssignOwnerUsername("");
      await loadActiveOrganization();
    } catch (err) {
      showToast({
        title: "Owner assignment failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setAssigningOwner(false);
    }
  };

  const handleDemoteSuperAdmin = async (target: AdminUserItem) => {
    if (target.platform_role !== "super_admin") return;
    try {
      await organizationService.adminUpdatePlatformRole(target.id, "user");
      showToast({
        title: "Platform role updated",
        description: `@${target.username} was demoted to user.`,
        variant: "success",
      });
      await loadAdminConsole();
    } catch (err) {
      showToast({
        title: "Role update failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  const handleToggleUserStatus = async (target: AdminUserItem) => {
    try {
      await organizationService.adminUpdateUserStatus(target.id, !target.is_active);
      showToast({
        title: "User status updated",
        description: `@${target.username} ${!target.is_active ? "activated" : "deactivated"}.`,
        variant: "success",
      });
      await loadAdminConsole();
    } catch (err) {
      showToast({
        title: "Status update failed",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
            Organizations &amp; Workspaces
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Switch between organizations, inspect repository access, and manage GitHub App installations.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            void refreshTenantData();
            void loadActiveOrganization();
            if (isSuperAdmin) void loadAdminConsole();
          }}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {organizations.length === 0 ? (
        <EmptyState
          title="No organizations yet"
          description="You do not belong to any active organization yet. Accept an invitation or ask a Super Admin to add you."
          icon={<Building2 className="h-8 w-8 text-slate-400" />}
        />
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          {organizations.map((org) => {
            const selected = org.id === activeOrgId;
            return (
              <button
                key={org.id}
                type="button"
                onClick={() => setActiveOrgId(org.id)}
                className={`rounded-xl border p-4 text-left transition-colors ${
                  selected
                    ? "border-sky-500 bg-sky-50/60 dark:border-sky-500/70 dark:bg-sky-500/10"
                    : "border-slate-200 bg-white hover:border-slate-300 dark:border-slate-800 dark:bg-slate-900 dark:hover:border-slate-700"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-900 dark:text-slate-100">
                    {org.name}
                  </span>
                  <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium uppercase text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                    {org.my_org_role ?? "member"}
                  </span>
                </div>
                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                  Slug: <span className="font-mono">{org.slug}</span>
                </p>
                <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">
                  {org.accessible_repository_count ?? 0} accessible repositories
                </p>
              </button>
            );
          })}
        </div>
      )}

      {orgError && <ErrorBanner message={orgError} onRetry={() => void loadActiveOrganization()} />}
      {loadingOrg && <LoadingState message="Loading organization details..." />}

      {detail && !loadingOrg && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card
            title={`${detail.name} Repositories`}
            subtitle={`Role: ${detail.my_org_role} · ${detail.accessible_repository_count} accessible`}
          >
            {orgRepos.length === 0 ? (
              <p className="text-sm text-slate-500 dark:text-slate-400">
                No repositories assigned to your account in this organization yet.
              </p>
            ) : (
              <ul className="divide-y divide-slate-200 dark:divide-slate-800">
                {orgRepos.map((repo) => (
                  <li key={repo.id} className="flex items-center justify-between gap-3 py-2.5">
                    <div>
                      <Link
                        to={`/repositories/${repo.id}`}
                        className="text-sm font-medium text-sky-600 hover:underline dark:text-sky-400"
                      >
                        {repo.full_name}
                      </Link>
                      <p className="text-xs text-slate-500 dark:text-slate-400">
                        Status: {repo.status} · ID #{repo.id}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="rounded bg-sky-500/15 px-2 py-0.5 text-[11px] font-semibold uppercase text-sky-700 dark:text-sky-300">
                        {repo.my_role}
                      </span>
                      <Link
                        to={`/repositories/${repo.id}`}
                        className="rounded border border-slate-200 px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                      >
                        Manage
                      </Link>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card
            title={`${detail.name} Members`}
            subtitle={`${detail.member_count} active members`}
          >
            {members.length === 0 ? (
              <p className="text-sm text-slate-500 dark:text-slate-400">No members found.</p>
            ) : (
              <ul className="divide-y divide-slate-200 dark:divide-slate-800">
                {members.map((m) => (
                  <li key={m.id} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                    <div className="flex items-center gap-2">
                      <Users className="h-4 w-4 text-slate-400" />
                      <div>
                        <p className="font-medium text-slate-900 dark:text-slate-100">
                          @{m.username}
                        </p>
                        {m.email && (
                          <p className="text-xs text-slate-500 dark:text-slate-400">{m.email}</p>
                        )}
                      </div>
                    </div>
                    <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-medium uppercase text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                      {m.role}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      )}

      {detail && canManageInstallations && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card
            title="GitHub App Installations"
            subtitle="Authorize organization repositories securely without user PATs"
            action={
              <button
                type="button"
                onClick={handleOpenGitHubSetupUrl}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-50 px-2.5 py-1 text-xs font-medium text-sky-700 hover:bg-sky-100 dark:bg-sky-500/10 dark:text-sky-300"
              >
                <Link2 className="h-3.5 w-3.5" />
                Install on GitHub
              </button>
            }
          >
            <form onSubmit={handleLinkInstallation} className="mb-4 flex gap-2">
              <input
                type="text"
                value={installIdInput}
                onChange={(e) => setInstallIdInput(e.target.value)}
                placeholder="GitHub Installation ID (e.g. 12345678)"
                className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
              />
              <button
                type="submit"
                disabled={linkingInstall}
                className="rounded-lg bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-60"
              >
                {linkingInstall ? "Linking..." : "Link Installation"}
              </button>
            </form>

            {installations.length === 0 ? (
              <p className="text-xs text-slate-500 dark:text-slate-400">
                No GitHub App installations linked to this organization yet.
              </p>
            ) : (
              <ul className="space-y-2">
                {installations.map((inst) => (
                  <li
                    key={inst.id}
                    className="flex items-center justify-between rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                  >
                    <div>
                      <p className="font-semibold text-slate-900 dark:text-slate-100">
                        {inst.account_login} (#{inst.installation_id})
                      </p>
                      <p className="text-slate-500 dark:text-slate-400">
                        PK #{inst.id} · Status: {inst.status}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void handleInspectInstallationRepos(inst.id)}
                      className="rounded border border-slate-200 px-2.5 py-1 font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200"
                    >
                      View Repos
                    </button>
                  </li>
                ))}
              </ul>
            )}

            {selectedInstallPk !== null && selectedInstallRepos.length > 0 && (
              <div className="mt-4 border-t border-slate-200 pt-3 dark:border-slate-800">
                <p className="mb-2 text-xs font-semibold text-slate-700 dark:text-slate-300">
                  Authorized Repositories (Installation #{selectedInstallPk})
                </p>
                <div className="max-h-40 space-y-1 overflow-y-auto text-xs">
                  {selectedInstallRepos.map((item) => {
                    const [o, r] = item.full_name.split("/", 2);
                    return (
                      <div key={item.github_repo_id} className="flex items-center justify-between py-1">
                        <span className="font-mono">{item.full_name}</span>
                        {item.already_connected ? (
                          <span className="text-emerald-600 dark:text-emerald-400">Connected</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => {
                              setConnectOwner(o || "");
                              setConnectRepoName(r || "");
                              setConnectInstallPk(String(selectedInstallPk));
                            }}
                            className="text-sky-600 hover:underline dark:text-sky-400"
                          >
                            Select
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </Card>

          <Card
            title="Connect Repository to Organization"
            subtitle="Connect a repository and assign its initial Repository Owner"
          >
            <form onSubmit={handleConnectRepo} className="space-y-3">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <input
                  type="text"
                  value={connectOwner}
                  onChange={(e) => setConnectOwner(e.target.value)}
                  placeholder="GitHub Owner (e.g. acme)"
                  className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
                <input
                  type="text"
                  value={connectRepoName}
                  onChange={(e) => setConnectRepoName(e.target.value)}
                  placeholder="Repository Name"
                  className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <input
                  type="text"
                  value={connectOwnerUsername}
                  onChange={(e) => setConnectOwnerUsername(e.target.value)}
                  placeholder={`Initial Owner GitHub Username (default @${user?.username})`}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
                <select
                  value={connectInstallPk}
                  onChange={(e) => setConnectInstallPk(e.target.value)}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                >
                  <option value="">
                    {isPasskeySession
                      ? "Select a GitHub App Installation (required)"
                      : "No GitHub App Installation (OAuth)"}
                  </option>
                  {installations.map((inst) => (
                    <option key={inst.id} value={inst.id}>
                      App #{inst.installation_id} ({inst.account_login})
                    </option>
                  ))}
                </select>
              </div>
              <button
                type="submit"
                disabled={connectingRepo}
                className="inline-flex items-center gap-2 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-60"
              >
                <FolderGit2 className="h-4 w-4" />
                {connectingRepo ? "Connecting..." : "Connect Repository"}
              </button>
            </form>
          </Card>
        </div>
      )}

      {isSuperAdmin && (
        <div className="space-y-6 border-t border-slate-200 pt-6 dark:border-slate-800">
          <div className="flex items-center gap-2">
            <Shield className="h-5 w-5 text-purple-600 dark:text-purple-400" />
            <h3 className="text-base font-semibold text-slate-900 dark:text-slate-100">
              Super Admin Platform Console
            </h3>
          </div>

          {loadingAdmin && <LoadingState message="Loading platform administration data..." />}

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Card title="Create Organization" subtitle="Create an isolated tenant workspace">
              <form onSubmit={handleCreateOrganization} className="space-y-3">
                <input
                  type="text"
                  value={newOrgName}
                  onChange={(e) => {
                    const val = e.target.value;
                    setNewOrgName(val);
                    if (!newOrgSlug) {
                      // keep slug helper easy without locking manual edits
                    }
                  }}
                  placeholder="Organization Name (e.g. Acme Engineering)"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
                <input
                  type="text"
                  value={newOrgSlug}
                  onChange={(e) => setNewOrgSlug(e.target.value)}
                  placeholder={`Slug (default: ${slugifyOrgName(newOrgName) || "acme-engineering"})`}
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-mono dark:border-slate-700 dark:bg-slate-950"
                />
                <button
                  type="submit"
                  disabled={creatingOrg}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-purple-600 px-4 py-2 text-sm font-medium text-white hover:bg-purple-500 disabled:opacity-60"
                >
                  <Plus className="h-4 w-4" />
                  {creatingOrg ? "Creating..." : "Create Organization"}
                </button>
              </form>
            </Card>

            <Card
              title="Assign Initial Repository Owner"
              subtitle="Assign or reassign a repository owner inside an organization"
            >
              <form onSubmit={handleAssignInitialOwner} className="space-y-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <select
                    value={assignOrgId}
                    onChange={(e) => setAssignOrgId(e.target.value)}
                    className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                  >
                    {adminOrgs.map((org) => (
                      <option key={org.id} value={org.id}>
                        {org.name} (#{org.id})
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    min={1}
                    value={assignRepoId}
                    onChange={(e) => setAssignRepoId(e.target.value)}
                    placeholder="Repository ID"
                    className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                  />
                </div>
                <input
                  type="text"
                  value={assignOwnerUsername}
                  onChange={(e) => setAssignOwnerUsername(e.target.value)}
                  placeholder="Target Owner GitHub Username"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
                <button
                  type="submit"
                  disabled={assigningOwner}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 dark:bg-sky-600 dark:hover:bg-sky-500"
                >
                  <UserCheck className="h-4 w-4" />
                  {assigningOwner ? "Assigning..." : "Assign Owner"}
                </button>
              </form>
            </Card>
          </div>

          {canManageInstallations && orgAuditLogs.length > 0 && (
            <Card
              title="Organization Audit Log"
              subtitle={`Recent security & membership events for ${detail?.name ?? "organization"}`}
            >
              <div className="max-h-64 space-y-2 overflow-y-auto">
                {orgAuditLogs.map((entry) => (
                  <div
                    key={entry.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                  >
                    <div>
                      <span className="font-mono font-semibold text-slate-900 dark:text-slate-100">
                        {entry.action}
                      </span>{" "}
                      <span className="text-slate-500">
                        by {entry.actor_username ? `@${entry.actor_username}` : "system"} ·{" "}
                        {entry.target_type} #{entry.target_id}
                      </span>
                    </div>
                    <span className="text-slate-400">{formatDateTime(entry.created_at)}</span>
                  </div>
                ))}
              </div>
            </Card>
          )}

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Card title="All Platform Organizations" subtitle={`${adminOrgs.length} organizations`}>
              <div className="space-y-2">
                {adminOrgs.map((org) => (
                  <div
                    key={org.id}
                    className="flex items-center justify-between rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800"
                  >
                    <div>
                      <p className="font-semibold text-slate-900 dark:text-slate-100">
                        {org.name} <span className="font-mono text-xs text-slate-500">({org.slug})</span>
                      </p>
                      <p className="text-xs text-slate-500 dark:text-slate-400">
                        ID #{org.id} · Status: {org.status} · Created {formatDateTime(org.created_at)}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void handleToggleOrgStatus(org)}
                      className={`rounded px-2.5 py-1 text-xs font-medium ${
                        org.status === "active"
                          ? "border border-amber-300 text-amber-700 hover:bg-amber-50 dark:border-amber-800 dark:text-amber-300"
                          : "border border-emerald-300 text-emerald-700 hover:bg-emerald-50 dark:border-emerald-800 dark:text-emerald-300"
                      }`}
                    >
                      {org.status === "active" ? "Suspend" : "Activate"}
                    </button>
                  </div>
                ))}
              </div>
            </Card>

            <Card
              title="Platform Users"
              subtitle={`${adminUsers.length} registered accounts`}
              action={
                <button
                  type="button"
                  onClick={() => setShowCreateOrgAdmin(true)}
                  className="inline-flex items-center gap-1 rounded-lg bg-purple-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-purple-500"
                >
                  <Plus className="h-3.5 w-3.5" />
                  Create Org Admin
                </button>
              }
            >
              <div className="max-h-96 space-y-2 overflow-y-auto">
                {adminUsers.map((u) => (
                  <div
                    key={u.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3 text-xs dark:border-slate-800"
                  >
                    <div>
                      <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                        @{u.username}
                      </p>
                      <p className="text-slate-500 dark:text-slate-400">
                        Platform: {u.platform_role} · Active: {u.is_active ? "Yes" : "No"}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      {u.platform_role === "super_admin" && (
                        <button
                          type="button"
                          onClick={() => void handleDemoteSuperAdmin(u)}
                          className="rounded border border-slate-200 px-2 py-1 font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200"
                        >
                          Demote User
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleToggleUserStatus(u)}
                        className="rounded border border-slate-200 px-2 py-1 font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200"
                      >
                        {u.is_active ? "Deactivate" : "Activate"}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <Card
              title="Production Security Readiness"
              subtitle={
                securityReadiness
                  ? `Environment: ${securityReadiness.environment} · ${
                      securityReadiness.ready_for_external_users
                        ? "Ready for external onboarding"
                        : "Action required before external onboarding"
                    }`
                  : "Security posture checklist"
              }
            >
              {securityReadiness ? (
                <div className="max-h-80 space-y-2 overflow-y-auto">
                  {securityReadiness.checks.map((chk) => (
                    <div
                      key={chk.id}
                      className="flex items-start justify-between gap-3 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                    >
                      <div>
                        <p className="font-semibold text-slate-900 dark:text-slate-100">
                          {chk.label}
                        </p>
                        <p className="text-slate-500 dark:text-slate-400">{chk.detail}</p>
                      </div>
                      <span
                        className={`shrink-0 rounded-full px-2 py-0.5 font-semibold uppercase ${
                          chk.status === "pass"
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                            : chk.status === "warn"
                              ? "bg-amber-500/15 text-amber-700 dark:text-amber-300"
                              : "bg-rose-500/15 text-rose-700 dark:text-rose-300"
                        }`}
                      >
                        {chk.status}
                      </span>
                    </div>
                  ))}
                </div>
              ) : (
                <EmptyState title="Readiness unavailable" description="Refresh to inspect security checks." />
              )}
            </Card>

            <Card
              title="Platform Audit Logs"
              subtitle={`${adminAuditLogs.length} recent administrative & security events`}
            >
              <div className="mb-3 flex gap-2">
                <input
                  type="text"
                  value={auditActionFilter}
                  onChange={(e) => setAuditActionFilter(e.target.value)}
                  placeholder="Filter by action (e.g. auth., admin., repository.)"
                  className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-950"
                />
                <button
                  type="button"
                  onClick={() => void loadAdminConsole()}
                  className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium hover:bg-slate-50 dark:border-slate-700 dark:hover:bg-slate-800"
                >
                  Apply
                </button>
              </div>
              {adminAuditLogs.length === 0 ? (
                <EmptyState title="No audit events" description="Audit activity will appear here." />
              ) : (
                <div className="max-h-72 space-y-2 overflow-y-auto">
                  {adminAuditLogs.map((entry) => (
                    <div
                      key={entry.id}
                      className="rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono font-semibold text-slate-900 dark:text-slate-100">
                          {entry.action}
                        </span>
                        <span className="text-slate-400">{formatDateTime(entry.created_at)}</span>
                      </div>
                      <p className="mt-0.5 text-slate-500 dark:text-slate-400">
                        Actor: {entry.actor_username ? `@${entry.actor_username}` : "system"} · Target:{" "}
                        {entry.target_type} #{entry.target_id}
                        {entry.ip_address ? ` · IP ${entry.ip_address}` : ""}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </Card>
          </div>
        </div>
      )}
      {showCreateOrgAdmin && (
        <CreateOrgAdminModal
          organizations={adminOrgs}
          defaultOrgId={activeOrgId}
          onClose={() => setShowCreateOrgAdmin(false)}
          onCreated={() => void loadAdminConsole()}
        />
      )}
    </div>
  );
}
