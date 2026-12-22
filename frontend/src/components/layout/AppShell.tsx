import { useState } from "react";
import { Outlet, useLocation } from "react-router-dom";
import { Sidebar } from "@/components/layout/Sidebar";
import { Topbar } from "@/components/layout/Topbar";

function resolveTitle(pathname: string): string {
  if (pathname === "/") return "Dashboard";
  if (pathname.startsWith("/organizations")) return "Organizations";
  if (pathname.startsWith("/invitations")) return "Invitations";
  if (pathname.startsWith("/repositories/")) return "Repository Settings & Members";
  if (pathname.startsWith("/repositories")) return "Repositories";
  if (pathname.startsWith("/pull-requests")) return "Pull Requests";
  if (pathname.startsWith("/jobs")) return "Background Jobs";
  if (pathname.startsWith("/intelligence")) return "Intelligence & Memory";
  if (pathname.startsWith("/reviews/")) return "Review Report";
  if (pathname.startsWith("/history")) return "Review History";
  if (pathname.startsWith("/settings")) return "Settings";
  return "CodeSentinel AI";
}

export function AppShell() {
  const [mobileOpen, setMobileOpen] = useState(false);
  const { pathname } = useLocation();

  return (
    <div className="min-h-screen bg-slate-50 dark:bg-slate-950">
      <Sidebar mobileOpen={mobileOpen} onClose={() => setMobileOpen(false)} />
      <div className="lg:pl-64 flex min-h-screen flex-col">
        <Topbar
          title={resolveTitle(pathname)}
          onOpenSidebar={() => setMobileOpen(true)}
        />
        <main className="flex-1 p-4 sm:p-6">
          <div className="mx-auto max-w-7xl">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
