import { useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { startAuthentication } from "@simplewebauthn/browser";
import type { PublicKeyCredentialRequestOptionsJSON } from "@simplewebauthn/browser";
import { Fingerprint, KeyRound, ShieldCheck } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useAuth } from "@/context/AuthContext";
import { formatWebAuthnError, isWebAuthnSupported } from "@/utils/webauthn";

export function AdminLogin() {
  const { user, loading, sessionExpired, clearSessionExpired, loginWithPasskey } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const webauthnSupported = isWebAuthnSupported();

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 dark:bg-slate-950">
        <LoadingState message="Checking authentication status..." />
      </div>
    );
  }

  if (user && user.auth_method === "passkey") {
    return <Navigate to="/organizations" replace />;
  }

  const handlePasskeySignIn = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!webauthnSupported) {
      setError("Your browser does not support WebAuthn passkeys. Please use a modern browser.");
      return;
    }
    setSubmitting(true);
    setError(null);
    clearSessionExpired();
    try {
      const { challenge_id, public_key } = await adminAuthService.getLoginOptions(
        email.trim() || undefined,
      );
      const assertion = await startAuthentication({
        optionsJSON: public_key as unknown as PublicKeyCredentialRequestOptionsJSON,
      });
      await loginWithPasskey(challenge_id, assertion);
      navigate("/organizations", { replace: true });
    } catch (err) {
      if (err && typeof err === "object" && "status" in err) {
        setError(getApiErrorMessage(err));
      } else {
        setError(formatWebAuthnError(err));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 dark:bg-slate-950">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-purple-500/15 p-2.5 text-purple-600 dark:text-purple-400">
            <ShieldCheck className="h-7 w-7" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white">
              Admin Sign In
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Passwordless WebAuthn / FIDO2 Passkey Authentication
            </p>
          </div>
        </div>

        <form onSubmit={handlePasskeySignIn} className="mt-6 space-y-4">
          {sessionExpired && (
            <div
              role="status"
              className="rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/50 dark:text-amber-200"
            >
              Your administrative session expired. Verify with your passkey to continue.
            </div>
          )}

          {!webauthnSupported && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-900 dark:border-rose-900/50 dark:bg-rose-950/40 dark:text-rose-200">
              Passkeys (WebAuthn) are not supported by this browser. Use a recent version of Chrome,
              Safari, Edge, or Firefox over HTTPS/localhost.
            </div>
          )}

          {error && <ErrorBanner message={error} />}

          <div>
            <label
              htmlFor="admin-email"
              className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300"
            >
              Admin Email (optional for discoverable passkey)
            </label>
            <input
              id="admin-email"
              type="email"
              autoComplete="username webauthn"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="admin@company.com"
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-950 dark:text-slate-100"
            />
          </div>

          <button
            type="submit"
            disabled={submitting || !webauthnSupported}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-purple-600 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-purple-500 disabled:opacity-60"
          >
            <Fingerprint className="h-4 w-4" />
            <span>{submitting ? "Waiting for authenticator..." : "Sign in with Passkey"}</span>
          </button>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-4 text-xs dark:border-slate-800">
            <Link to="/admin/enroll" className="text-sky-600 hover:underline dark:text-sky-400">
              Have an enrollment code?
            </Link>
            <Link to="/admin/recovery" className="text-slate-500 hover:underline dark:text-slate-400">
              Lost passkey?
            </Link>
          </div>

          <div className="flex items-center justify-between pt-1 text-xs text-slate-500 dark:text-slate-400">
            <span className="inline-flex items-center gap-1.5">
              <KeyRound className="h-3.5 w-3.5" />
              User verification required
            </span>
            <Link to="/login" className="hover:underline">
              Developer GitHub Login
            </Link>
          </div>
        </form>
      </div>
    </div>
  );
}
