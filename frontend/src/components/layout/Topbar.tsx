import { useEffect, useState } from "react";
import { LogOut, Menu, Moon, Sun, User } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { reviewService } from "@/api/reviewService";
import { useOptionalAuth } from "@/context/AuthContext";
import { useTheme } from "@/context/ThemeContext";

interface TopbarProps {
  title: string;
  onOpenSidebar: () => void;
}

export function Topbar({ title, onOpenSidebar }: TopbarProps) {
  const { theme, toggleTheme } = useTheme();
  const auth = useOptionalAuth();
  const navigate = useNavigate();
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);

  useEffect(() => {
    let active = true;
    reviewService
      .getHealthStatus()
      .then((res) => {
        if (active) {
          setApiOnline(res.status === "healthy");
        }
      })
      .catch(() => {
        if (active) {
          setApiOnline(false);
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const handleLogout = async () => {
    if (!auth) return;
    await auth.logout();
    navigate("/login", { replace: true });
  };

  return (
    <header className="sticky top-0 z-20 flex h-16 items-center justify-between border-b border-slate-200 bg-white/90 px-4 backdrop-blur-sm sm:px-6 dark:border-slate-800 dark:bg-slate-900/90">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onOpenSidebar}
          aria-label="Open navigation menu"
          className="rounded-lg p-2 text-slate-600 hover:bg-slate-100 lg:hidden dark:text-slate-300 dark:hover:bg-slate-800"
        >
          <Menu className="h-5 w-5" />
        </button>
        <h1 className="text-lg font-semibold text-slate-900 dark:text-slate-100">
          {title}
        </h1>
      </div>

      <div className="flex items-center gap-3">
        <div
          className="hidden sm:inline-flex items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs font-medium text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
          title="Backend API status"
        >
          <span
            className={`h-2 w-2 rounded-full ${
              apiOnline === true
                ? "bg-emerald-500"
                : apiOnline === false
                  ? "bg-rose-500"
                  : "bg-slate-400"
            }`}
          />
          <span>
            {apiOnline === true
              ? "API Online"
              : apiOnline === false
                ? "API Offline"
                : "Checking API..."}
          </span>
        </div>

        {auth?.user && (
          <div className="flex items-center gap-2">
            <div className="hidden md:inline-flex items-center gap-2 rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-xs dark:border-slate-700 dark:bg-slate-800">
              <User className="h-3.5 w-3.5 text-slate-500 dark:text-slate-400" />
              <span className="font-medium text-slate-800 dark:text-slate-200">
                @{auth.user.username}
              </span>
              <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-sky-700 dark:text-sky-300">
                {auth.user.role}
              </span>
            </div>
            <button
              type="button"
              onClick={handleLogout}
              aria-label="Sign out"
              title="Sign out"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">Sign Out</span>
            </button>
          </div>
        )}

        <button
          type="button"
          onClick={toggleTheme}
          aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}
          className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
        >
          {theme === "dark" ? (
            <Sun className="h-4 w-4 text-amber-400" />
          ) : (
            <Moon className="h-4 w-4" />
          )}
        </button>
      </div>
    </header>
  );
}
