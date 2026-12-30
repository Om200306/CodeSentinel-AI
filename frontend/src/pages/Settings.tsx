import { useCallback, useEffect, useState } from "react";
import { LogOut, RefreshCw, Server, Shield, Sliders, UserCheck } from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { API_BASE_URL, getApiErrorMessage } from "@/api/axios";
import { reviewService } from "@/api/reviewService";
import { StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useOptionalAuth } from "@/context/AuthContext";
import { useOptionalTenant } from "@/context/TenantContext";
import { useTheme } from "@/context/ThemeContext";
import { useToast } from "@/context/ToastContext";
import type { GitHubConnectionResponse, HealthResponse } from "@/types/api";

const POLL_KEY = "codesentinel-poll-interval";

export function Settings() {
  const { theme, setTheme } = useTheme();
  const { showToast } = useToast();
  const auth = useOptionalAuth();
  const tenant = useOptionalTenant();
  const navigate = useNavigate();

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [github, setGithub] = useState<GitHubConnectionResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pollInterval, setPollInterval] = useState<string>(() => {
    if (typeof window === "undefined") return "2500";
    return window.localStorage.getItem(POLL_KEY) ?? "2500";
  });

  const isPasskeySession = auth?.user?.auth_method === "passkey";
  const authLoading = auth?.loading ?? false;

  const checkConnections = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (isPasskeySession) {
        const healthRes = await reviewService.getHealthStatus();
        setHealth(healthRes);
        setGithub(null);
      } else {
        const [healthRes, ghRes] = await Promise.all([
          reviewService.getHealthStatus(),
          reviewService.getGitHubConnection(),
        ]);
        setHealth(healthRes);
        setGithub(ghRes);
      }
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [isPasskeySession]);

  useEffect(() => {
    if (authLoading) return;
    void checkConnections();
  }, [authLoading, checkConnections]);

  const handlePollChange = (value: string) => {
    setPollInterval(value);
    window.localStorage.setItem(POLL_KEY, value);
    showToast({
      title: "Preferences saved",
      description: `Job polling interval set to ${Number(value) / 1000}s.`,
      variant: "success",
    });
  };

  return (
    <div className="space-y-6">
      {error && <ErrorBanner message={error} onRetry={checkConnections} />}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <Card
          title="Backend & GitHub Integration"
          subtitle="Live connectivity checks (tokens remain server-side)"
          action={
            <button
              type="button"
              onClick={checkConnections}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Re-check
            </button>
          }
        >
          {loading ? (
            <LoadingState message="Checking backend services..." />
          ) : (
            <dl className="space-y-4 text-sm">
              <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
                <dt className="flex items-center gap-2 text-slate-600 dark:text-slate-400">
                  <Server className="h-4 w-4" />
                  Backend API URL
                </dt>
                <dd className="font-mono text-xs text-slate-900 dark:text-slate-100">
                  {API_BASE_URL}
                </dd>
              </div>
              <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
                <dt className="text-slate-600 dark:text-slate-400">API Health</dt>
                <dd>
                  <StatusBadge status={health?.status === "healthy" ? "success" : "failure"} />
                </dd>
              </div>
              <div className="flex items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-800">
                <dt className="flex items-center gap-2 text-slate-600 dark:text-slate-400">
                  <Shield className="h-4 w-4" />
                  GitHub Integration
                </dt>
                <dd>
                  {isPasskeySession ? (
                    <span className="inline-flex items-center rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                      GitHub App (Passkey session)
                    </span>
                  ) : (
                    <StatusBadge status={github?.status === "connected" ? "success" : "failure"} />
                  )}
                </dd>
              </div>
              {github && (
                <div className="flex items-center justify-between">
                  <dt className="text-slate-600 dark:text-slate-400">
                    Authenticated GitHub User
                  </dt>
                  <dd className="font-medium text-slate-900 dark:text-slate-100">
                    @{github.username}
                    {github.name ? ` (${github.name})` : ""}
                  </dd>
                </div>
              )}
            </dl>
          )}
        </Card>

        <Card
          title="Dashboard Preferences"
          subtitle="Stored locally in your browser"
          action={<Sliders className="h-4 w-4 text-slate-400" />}
        >
          <div className="space-y-5 text-sm">
            <div>
              <label className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
                Color Theme
              </label>
              <div className="mt-2 flex gap-2">
                {(["dark", "light"] as const).map((option) => (
                  <button
                    key={option}
                    type="button"
                    onClick={() => setTheme(option)}
                    className={`rounded-lg border px-4 py-2 text-xs font-medium capitalize ${
                      theme === option
                        ? "border-sky-500 bg-sky-50 text-sky-700 dark:bg-sky-500/20 dark:text-sky-300"
                        : "border-slate-200 text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-800"
                    }`}
                  >
                    {option}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label
                htmlFor="poll-interval"
                className="block text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400"
              >
                Background Job Polling Interval
              </label>
              <select
                id="poll-interval"
                value={pollInterval}
                onChange={(e) => handlePollChange(e.target.value)}
                className="mt-2 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
              >
                <option value="2500">Every 2.5 seconds (Default)</option>
                <option value="5000">Every 5 seconds</option>
                <option value="10000">Every 10 seconds</option>
              </select>
            </div>
          </div>
        </Card>
      </div>

      {auth?.user && (
        <Card
          title="Authenticated Session"
          subtitle="CodeSentinel AI application identity & role"
          action={
            <button
              type="button"
              onClick={async () => {
                await auth.logout();
                navigate("/login", { replace: true });
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50 dark:border-rose-900/50 dark:text-rose-300 dark:hover:bg-rose-950/40"
            >
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </button>
          }
        >
          <div className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-3">
            <div>
              <p className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                <UserCheck className="h-3.5 w-3.5" />
                Account
              </p>
              <p className="mt-1 font-medium text-slate-900 dark:text-slate-100">
                @{auth.user.username}
              </p>
            </div>
            <div>
              <p className="text-xs text-slate-500 dark:text-slate-400">Platform &amp; Workspace Role</p>
              <p className="mt-1 font-medium uppercase text-sky-600 dark:text-sky-400">
                {auth.user.platform_role === "super_admin"
                  ? "Super Admin"
                  : tenant?.activeOrg
                    ? `${tenant.activeOrg.name} (${tenant.activeOrg.my_org_role ?? "member"})`
                    : auth.user.role}
              </p>
            </div>
            <div>
              <p className="text-xs text-slate-500 dark:text-slate-400">Authentication Method</p>
              <p className="mt-1 font-medium text-slate-900 dark:text-slate-100">
                {auth.user.auth_method === "passkey" ? (
                  <Link
                    to="/admin/security"
                    className="text-purple-600 hover:underline dark:text-purple-400"
                  >
                    Passkey (WebAuthn) — Manage
                  </Link>
                ) : auth.user.has_github_token ? (
                  "GitHub OAuth (encrypted server-side)"
                ) : (
                  "GitHub OAuth"
                )}
              </p>
            </div>
          </div>
        </Card>
      )}

      <Card title="Application Information">
        <div className="grid grid-cols-1 gap-4 text-sm sm:grid-cols-3">
          <div>
            <p className="text-xs text-slate-500 dark:text-slate-400">Application</p>
            <p className="mt-1 font-medium text-slate-900 dark:text-slate-100">
              CodeSentinel AI Dashboard
            </p>
          </div>
          <div>
            <p className="text-xs text-slate-500 dark:text-slate-400">Pipeline Stack</p>
            <p className="mt-1 font-medium text-slate-900 dark:text-slate-100">
              FastAPI · LangGraph · Celery · PostgreSQL
            </p>
          </div>
          <div>
            <p className="text-xs text-slate-500 dark:text-slate-400">Security Model</p>
            <p className="mt-1 font-medium text-slate-900 dark:text-slate-100">
              Human-approved GitHub publishing & isolated Docker sandbox
            </p>
          </div>
        </div>
      </Card>
    </div>
  );
}
