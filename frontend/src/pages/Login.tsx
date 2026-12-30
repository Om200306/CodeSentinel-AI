import { useState } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { Github, Lock, ShieldCheck } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useAuth } from "@/context/AuthContext";

export function Login() {
  const { user, loading, sessionExpired, clearSessionExpired, startGitHubLogin } = useAuth();
  const location = useLocation();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const destination =
    (location.state as { from?: string } | null)?.from || "/";

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 dark:bg-slate-950">
        <LoadingState message="Checking authentication status..." />
      </div>
    );
  }

  if (user) {
    return <Navigate to={destination} replace />;
  }

  const handleGitHubSignIn = async () => {
    setSubmitting(true);
    setError(null);
    clearSessionExpired();
    try {
      if (typeof window !== "undefined" && destination && destination !== "/") {
        window.sessionStorage.setItem("codesentinel.post_login_redirect", destination);
      }
      await startGitHubLogin();
    } catch (err) {
      setError(getApiErrorMessage(err));
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 dark:bg-slate-950">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-sky-500/15 p-2.5 text-sky-600 dark:text-sky-400">
            <ShieldCheck className="h-7 w-7" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white">
              CodeSentinel AI
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              AI Code Review &amp; Security Platform
            </p>
          </div>
        </div>

        <div className="mt-6 space-y-4">
          {sessionExpired && (
            <div
              role="status"
              className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/50 dark:text-amber-200"
            >
              Your session has expired. Please sign in again with GitHub to continue.
            </div>
          )}

          {error && <ErrorBanner message={error} />}

          <p className="text-sm leading-relaxed text-slate-600 dark:text-slate-300">
            Sign in with your GitHub account to access your repositories, background review jobs,
            and human-approved pull request reviews.
          </p>

          <button
            type="button"
            disabled={submitting}
            onClick={handleGitHubSignIn}
            className="flex w-full items-center justify-center gap-2.5 rounded-lg bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-slate-800 disabled:opacity-60 dark:bg-sky-600 dark:hover:bg-sky-500"
          >
            <Github className="h-4 w-4" />
            <span>{submitting ? "Redirecting to GitHub..." : "Continue with GitHub"}</span>
          </button>

          <div className="flex items-center gap-2 pt-2 text-xs text-slate-500 dark:text-slate-400">
            <Lock className="h-3.5 w-3.5 shrink-0" />
            <span>
              GitHub OAuth tokens are encrypted server-side and never exposed to the browser.
            </span>
          </div>

          <div className="border-t border-slate-200 pt-3 text-center text-xs dark:border-slate-800">
            <Link
              to="/admin/login"
              className="font-medium text-purple-600 hover:underline dark:text-purple-400"
            >
              Administrator? Sign in with Passkey →
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
