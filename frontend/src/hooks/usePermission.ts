import { useMemo } from "react";
import { useOptionalAuth } from "@/context/AuthContext";
import { useOptionalTenant } from "@/context/TenantContext";
import type { RepoRole } from "@/types/api";

export const PERM_REPO_READ = "repo:read";
export const PERM_REPO_SETTINGS = "repo:settings";
export const PERM_REPO_ARCHIVE = "repo:archive";
export const PERM_REPO_TRANSFER = "repo:transfer";
export const PERM_MEMBER_READ = "member:read";
export const PERM_MEMBER_INVITE = "member:invite";
export const PERM_MEMBER_MANAGE = "member:manage";
export const PERM_PR_READ = "pr:read";
export const PERM_PR_PUBLISH = "pr:publish";
export const PERM_REVIEW_READ = "review:read";
export const PERM_REVIEW_RUN = "review:run";
export const PERM_TEST_RUN = "test:run";
export const PERM_MEMORY_READ = "memory:read";
export const PERM_MEMORY_WRITE = "memory:write";
export const PERM_MEMORY_CLEAR = "memory:clear";
export const PERM_INTELLIGENCE_READ = "intelligence:read";
export const PERM_JOB_READ = "job:read";
export const PERM_JOB_CANCEL = "job:cancel";

const LEGACY_WRITE_PERMISSIONS = new Set<string>([
  PERM_REPO_SETTINGS,
  PERM_REPO_ARCHIVE,
  PERM_REPO_TRANSFER,
  PERM_MEMBER_INVITE,
  PERM_MEMBER_MANAGE,
  PERM_PR_PUBLISH,
  PERM_REVIEW_RUN,
  PERM_TEST_RUN,
  PERM_MEMORY_WRITE,
  PERM_MEMORY_CLEAR,
  PERM_JOB_CANCEL,
]);

export interface RepoPermissionHookResult {
  role: RepoRole | string | null;
  status: string | null;
  permissions: string[];
  isSuperAdmin: boolean;
  isOrgAdmin: boolean;
  can: (permission: string) => boolean;
  canAnyReviewableRepo: boolean;
}

export function useRepoPermissions(repoId?: number | null): RepoPermissionHookResult {
  const auth = useOptionalAuth();
  const tenant = useOptionalTenant();
  const user = auth?.user ?? null;

  const isSuperAdmin =
    Boolean(tenant?.isSuperAdmin) || user?.platform_role === "super_admin";
  const isOrgAdmin = isSuperAdmin || tenant?.activeOrg?.my_org_role === "org_admin";

  return useMemo(() => {
    const repoMap = tenant?.permissions?.repositories;
    const hasMultiTenantPerms = Boolean(repoMap && Object.keys(repoMap).length > 0);

    const canAnyReviewableRepo = hasMultiTenantPerms
      ? Object.values(repoMap!).some(
          (entry) =>
            entry.status === "active" && entry.permissions.includes(PERM_REVIEW_RUN),
        )
      : user?.role === "admin" || user?.role === "developer";

    if (repoId !== undefined && repoId !== null && repoMap && repoMap[repoId]) {
      const entry = repoMap[repoId];
      const permSet = new Set(entry.permissions);
      return {
        role: entry.role,
        status: entry.status,
        permissions: entry.permissions,
        isSuperAdmin,
        isOrgAdmin,
        can: (perm: string) => permSet.has(perm),
        canAnyReviewableRepo,
      };
    }

    // Fallback for un-migrated legacy personal repositories or standalone component renders
    const standaloneRender = auth === null && tenant === null;
    const legacyCanWrite = standaloneRender || Boolean(user && user.role !== "viewer");
    return {
      role: user?.role ?? null,
      status: "active",
      permissions: [],
      isSuperAdmin,
      isOrgAdmin,
      can: (perm: string) => {
        if (standaloneRender) return true;
        if (!user) return false;
        if (LEGACY_WRITE_PERMISSIONS.has(perm)) {
          return legacyCanWrite;
        }
        return true;
      },
      canAnyReviewableRepo,
    };
  }, [isOrgAdmin, isSuperAdmin, repoId, tenant?.permissions, user]);
}
