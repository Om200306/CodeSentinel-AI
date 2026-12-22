import type { ReactNode } from "react";
import { Lock } from "lucide-react";
import { useRepoPermissions } from "@/hooks/usePermission";

interface RequirePermissionProps {
  repoId?: number | null;
  permission: string;
  fallback?: ReactNode;
  children: ReactNode;
}

export function RequirePermission({
  repoId,
  permission,
  fallback = null,
  children,
}: RequirePermissionProps) {
  const { can } = useRepoPermissions(repoId);
  if (!can(permission)) {
    return <>{fallback}</>;
  }
  return <>{children}</>;
}

interface ReadOnlyViewerBannerProps {
  role?: string | null;
  message?: string;
}

export function ReadOnlyViewerBanner({
  role,
  message = "Read-only access: running reviews, modifying review memory, and publishing PR reviews are disabled for your role on this repository.",
}: ReadOnlyViewerBannerProps) {
  return (
    <div
      role="status"
      className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-300"
    >
      <Lock className="h-3.5 w-3.5 shrink-0 text-slate-400" />
      <span>
        {role ? (
          <strong className="mr-1 uppercase text-slate-800 dark:text-slate-100">
            {role}:
          </strong>
        ) : null}
        {message}
      </span>
    </div>
  );
}
