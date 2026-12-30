import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { ShieldAlert } from "lucide-react";
import { LoadingState } from "@/components/common/LoadingState";
import { useAuth } from "@/context/AuthContext";
import { useOptionalTenant } from "@/context/TenantContext";
import type { UserRole } from "@/types/api";

interface ProtectedRouteProps {
  children: ReactNode;
  allowedRoles?: UserRole[];
  requireSuperAdmin?: boolean;
  requireOrgAdmin?: boolean;
  requirePasskeyAuth?: boolean;
}

export function ProtectedRoute({
  children,
  allowedRoles,
  requireSuperAdmin = false,
  requireOrgAdmin = false,
  requirePasskeyAuth = false,
}: ProtectedRouteProps) {
  const { user, loading } = useAuth();
  const tenant = useOptionalTenant();
  const location = useLocation();

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 dark:bg-slate-950">
        <LoadingState message="Verifying your session..." />
      </div>
    );
  }

  if (!user) {
    const loginPath = requirePasskeyAuth ? "/admin/login" : "/login";
    return <Navigate to={loginPath} replace state={{ from: location.pathname + location.search }} />;
  }

  if (requirePasskeyAuth && user.auth_method !== "passkey") {
    return <Navigate to="/admin/login" replace state={{ from: location.pathname + location.search }} />;
  }

  const isSuperAdmin =
    Boolean(tenant?.isSuperAdmin) || user.platform_role === "super_admin";
  const isOrgAdmin =
    isSuperAdmin || tenant?.activeOrg?.my_org_role === "org_admin";

  const restrictedByPlatform = requireSuperAdmin && !isSuperAdmin;
  const restrictedByOrgAdmin = requireOrgAdmin && !isOrgAdmin;
  const restrictedByLegacyRole = Boolean(
    allowedRoles && !allowedRoles.includes(user.role),
  );

  if (restrictedByPlatform || restrictedByOrgAdmin || restrictedByLegacyRole) {
    return (
      <div className="flex min-h-[60vh] items-center justify-center px-4">
        <div className="max-w-md rounded-xl border border-amber-200 bg-white p-6 text-center dark:border-amber-900/50 dark:bg-slate-900">
          <ShieldAlert className="mx-auto h-8 w-8 text-amber-500" />
          <h2 className="mt-3 text-base font-semibold text-slate-900 dark:text-slate-100">
            Access Restricted
          </h2>
          <p className="mt-1.5 text-sm text-slate-600 dark:text-slate-400">
            {requireSuperAdmin
              ? "Super Admin privileges are required to view this section."
              : requireOrgAdmin
                ? "Organization Admin privileges are required to view this section."
                : `Your current role (${user.role}) does not have permission to view this section.`}
          </p>
        </div>
      </div>
    );
  }

  return <>{children}</>;
}
