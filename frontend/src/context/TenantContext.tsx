import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { invitationService } from "@/api/invitationService";
import { organizationService } from "@/api/organizationService";
import { useOptionalAuth } from "@/context/AuthContext";
import type {
  EffectivePermissionsResponse,
  InvitationPreviewResponse,
  OrganizationItem,
  RepoRole,
} from "@/types/api";

const ACTIVE_ORG_STORAGE_KEY = "codesentinel.active_org_id";

function readStoredOrgId(): number | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(ACTIVE_ORG_STORAGE_KEY);
    if (!raw) return null;
    const parsed = Number(raw);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

function writeStoredOrgId(orgId: number | null): void {
  if (typeof window === "undefined") return;
  try {
    if (orgId === null) {
      window.localStorage.removeItem(ACTIVE_ORG_STORAGE_KEY);
    } else {
      window.localStorage.setItem(ACTIVE_ORG_STORAGE_KEY, String(orgId));
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
}

interface TenantContextValue {
  organizations: OrganizationItem[];
  activeOrg: OrganizationItem | null;
  activeOrgId: number | null;
  setActiveOrgId: (orgId: number | null) => void;
  activeRepoId: number | null;
  setActiveRepoId: (repoId: number | null) => void;
  permissions: EffectivePermissionsResponse | null;
  pendingInvitations: InvitationPreviewResponse[];
  isSuperAdmin: boolean;
  loading: boolean;
  refreshTenantData: () => Promise<void>;
  getRepoRole: (repoId: number) => RepoRole | string | null;
  hasRepoPermission: (repoId: number, permission: string) => boolean;
}

const TenantContext = createContext<TenantContextValue | undefined>(undefined);

export function TenantProvider({ children }: { children: ReactNode }) {
  const auth = useOptionalAuth();
  const user = auth?.user ?? null;

  const [organizations, setOrganizations] = useState<OrganizationItem[]>([]);
  const [activeOrgId, setActiveOrgIdState] = useState<number | null>(() => readStoredOrgId());
  const [activeRepoId, setActiveRepoId] = useState<number | null>(null);
  const [permissions, setPermissions] = useState<EffectivePermissionsResponse | null>(null);
  const [pendingInvitations, setPendingInvitations] = useState<InvitationPreviewResponse[]>([]);
  const [loading, setLoading] = useState(false);

  const setActiveOrgId = useCallback((orgId: number | null) => {
    setActiveOrgIdState(orgId);
    writeStoredOrgId(orgId);
    setActiveRepoId(null);
  }, []);

  const refreshTenantData = useCallback(async () => {
    if (!user) {
      setOrganizations([]);
      setPermissions(null);
      setPendingInvitations([]);
      return;
    }

    setLoading(true);
    try {
      const [orgsRes, permsRes, invitesRes] = await Promise.allSettled([
        organizationService.listMyOrganizations(100, 0),
        organizationService.getMyPermissions(),
        invitationService.listPending(),
      ]);

      let nextOrgs: OrganizationItem[] = [];
      if (orgsRes.status === "fulfilled") {
        nextOrgs = orgsRes.value.items ?? [];
        setOrganizations(nextOrgs);
      }

      if (permsRes.status === "fulfilled") {
        setPermissions(permsRes.value);
      }

      if (invitesRes.status === "fulfilled") {
        setPendingInvitations(invitesRes.value ?? []);
      }

      if (nextOrgs.length > 0) {
        setActiveOrgIdState((current) => {
          const valid = current !== null && nextOrgs.some((o) => o.id === current);
          const resolved = valid ? current : nextOrgs[0].id;
          writeStoredOrgId(resolved);
          return resolved;
        });
      } else {
        setActiveOrgIdState(null);
        writeStoredOrgId(null);
      }
    } finally {
      setLoading(false);
    }
  }, [user]);

  useEffect(() => {
    void refreshTenantData();
  }, [refreshTenantData]);

  const activeOrg = useMemo(
    () => organizations.find((o) => o.id === activeOrgId) ?? null,
    [organizations, activeOrgId],
  );

  const isSuperAdmin =
    Boolean(permissions?.is_super_admin) || user?.platform_role === "super_admin";

  const getRepoRole = useCallback(
    (repoId: number): RepoRole | string | null => {
      const summary = permissions?.repositories?.[repoId];
      return summary?.role ?? null;
    },
    [permissions],
  );

  const hasRepoPermission = useCallback(
    (repoId: number, permission: string): boolean => {
      const summary = permissions?.repositories?.[repoId];
      if (!summary) return false;
      return summary.permissions.includes(permission);
    },
    [permissions],
  );

  return (
    <TenantContext.Provider
      value={{
        organizations,
        activeOrg,
        activeOrgId,
        setActiveOrgId,
        activeRepoId,
        setActiveRepoId,
        permissions,
        pendingInvitations,
        isSuperAdmin,
        loading,
        refreshTenantData,
        getRepoRole,
        hasRepoPermission,
      }}
    >
      {children}
    </TenantContext.Provider>
  );
}

export function useTenant(): TenantContextValue {
  const ctx = useContext(TenantContext);
  if (!ctx) {
    throw new Error("useTenant must be used within TenantProvider");
  }
  return ctx;
}

export function useOptionalTenant(): TenantContextValue | null {
  return useContext(TenantContext) ?? null;
}
