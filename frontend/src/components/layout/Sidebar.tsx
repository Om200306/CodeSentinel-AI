import { NavLink } from "react-router-dom";
import { useOptionalAuth } from "@/context/AuthContext";
import { useOptionalTenant } from "@/context/TenantContext";
import {
  Activity,
  Brain,
  Building2,
  FolderGit2,
  Mail,
  GitPullRequest,
  History,
  LayoutDashboard,
  Settings,
  ShieldCheck,
  X,
} from "lucide-react";

const NAV_ITEMS = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/organizations", label: "Organizations", icon: Building2 },
  { to: "/repositories", label: "Repositories", icon: FolderGit2 },
  { to: "/invitations", label: "Invitations", icon: Mail },
  { to: "/pull-requests", label: "Pull Requests", icon: GitPullRequest },
  { to: "/jobs", label: "Background Jobs", icon: Activity },
  { to: "/intelligence", label: "Intelligence & Memory", icon: Brain },
  { to: "/history", label: "Review History", icon: History },
  { to: "/settings", label: "Settings", icon: Settings },
];

interface SidebarProps {
  mobileOpen: boolean;
  onClose: () => void;
}

export function Sidebar({ mobileOpen, onClose }: SidebarProps) {
  const auth = useOptionalAuth();
  const tenant = useOptionalTenant();
  const pendingInviteCount = tenant?.pendingInvitations.length ?? 0;
  const isPasskeyAdmin = auth?.user?.auth_method === "passkey";
  const items = isPasskeyAdmin
    ? [...NAV_ITEMS, { to: "/admin/security", label: "Admin Security", icon: ShieldCheck, end: false }]
    : NAV_ITEMS;
  const navContent = (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center justify-between border-b border-slate-200 px-5 dark:border-slate-800">
        <div className="flex items-center gap-2.5">
          <div className="rounded-lg bg-sky-500/15 p-1.5 text-sky-600 dark:text-sky-400">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <p className="text-sm font-bold tracking-tight text-slate-900 dark:text-white">
              CodeSentinel AI
            </p>
            <p className="text-[11px] text-slate-500 dark:text-slate-400">
              Code Review Agent
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close navigation menu"
          className="rounded-lg p-1 text-slate-500 hover:bg-slate-100 lg:hidden dark:hover:bg-slate-800"
        >
          <X className="h-5 w-5" />
        </button>
      </div>

      <nav className="flex-1 space-y-1 p-3" aria-label="Primary">
        {items.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            onClick={onClose}
            className={({ isActive }) =>
              `flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition-colors ${
                isActive
                  ? "bg-sky-50 text-sky-700 dark:bg-sky-500/15 dark:text-sky-300"
                  : "text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-100"
              }`
            }
          >
            <Icon className="h-4 w-4 shrink-0" />
            <span className="flex-1">{label}</span>
            {to === "/invitations" && pendingInviteCount > 0 && (
              <span className="rounded-full bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700 dark:text-amber-300">
                {pendingInviteCount}
              </span>
            )}
          </NavLink>
        ))}
      </nav>
    </div>
  );

  return (
    <>
      <aside className="hidden lg:fixed lg:inset-y-0 lg:left-0 lg:z-30 lg:block lg:w-64 lg:border-r lg:border-slate-200 lg:bg-white lg:dark:border-slate-800 lg:dark:bg-slate-900">
        {navContent}
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-slate-950/60"
            onClick={onClose}
            aria-hidden="true"
          />
          <aside className="relative z-50 w-64 border-r border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
            {navContent}
          </aside>
        </div>
      )}
    </>
  );
}
