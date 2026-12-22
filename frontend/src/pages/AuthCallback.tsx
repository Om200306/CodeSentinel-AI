import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useAuth } from "@/context/AuthContext";
import { useToast } from "@/context/ToastContext";
import type { AuthenticatedUser } from "@/types/api";

export function AuthCallback() {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { user, loading: authLoading, completeOAuthExchange } = useAuth();
  const { showToast } = useToast();
  const [error, setError] = useState<string | null>(null);
  const startedRef = useRef(false);

  useEffect(() => {
    const oauthError = searchParams.get("error_description") || searchParams.get("error");
    if (oauthError) {
      if (startedRef.current) return;
      startedRef.current = true;
      setError(`GitHub authorization failed: ${oauthError}`);
      return;
    }

    // Wait for AuthProvider's initial /auth/me check when the backend callback
    // completes OAuth via HttpOnly cookies and redirects without ?code=&state=.
    if (authLoading || startedRef.current) return;
    startedRef.current = true;

    const finishSignIn = (authenticatedUser: AuthenticatedUser) => {
      showToast({
        title: "Signed in",
        description: `Welcome back, @${authenticatedUser.username}.`,
        variant: "success",
      });
      let nextPath = "/";
      if (typeof window !== "undefined") {
        const stored = window.sessionStorage.getItem("codesentinel.post_login_redirect");
        if (stored && stored.startsWith("/") && !stored.startsWith("//")) {
          nextPath = stored;
        }
        window.sessionStorage.removeItem("codesentinel.post_login_redirect");
      }
      navigate(nextPath, { replace: true });
    };

    const code = searchParams.get("code");
    const state = searchParams.get("state");
    if (code && state) {
      completeOAuthExchange(code, state)
        .then(finishSignIn)
        .catch((err) => {
          setError(getApiErrorMessage(err));
        });
      return;
    }

    if (user) {
      finishSignIn(user);
      return;
    }

    setError("Missing OAuth authorization code or state parameter.");
  }, [authLoading, completeOAuthExchange, navigate, searchParams, showToast, user]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 dark:bg-slate-950">
      <div className="w-full max-w-md space-y-4 rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        {error ? (
          <>
            <ErrorBanner message={error} />
            <div className="text-center">
              <Link
                to="/login"
                className="inline-flex rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500"
              >
                Return to Sign In
              </Link>
            </div>
          </>
        ) : (
          <LoadingState message="Completing GitHub authentication..." />
        )}
      </div>
    </div>
  );
}
