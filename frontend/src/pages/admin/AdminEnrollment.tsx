import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { startRegistration } from "@simplewebauthn/browser";
import type { PublicKeyCredentialCreationOptionsJSON } from "@simplewebauthn/browser";
import { CheckCircle2, Clock, Fingerprint, KeyRound } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import type { AdminVerificationPreview } from "@/types/api";
import { formatWebAuthnError, isWebAuthnSupported } from "@/utils/webauthn";

export function AdminEnrollment() {
  const [secret, setSecret] = useState("");
  const [credentialName, setCredentialName] = useState("My Admin Passkey");
  const [reqInfo, setReqInfo] = useState<AdminVerificationPreview | null>(null);
  const [completed, setCompleted] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const webauthnSupported = isWebAuthnSupported();

  const pollStatus = useCallback(async (requestId: string) => {
    try {
      const updated = await adminAuthService.getVerificationStatus(requestId);
      setReqInfo(updated);
    } catch {
      // Keep existing state on transient poll error.
    }
  }, []);

  useEffect(() => {
    if (!reqInfo || reqInfo.status !== "PENDING") return;
    const timer = window.setInterval(() => {
      void pollStatus(reqInfo.request_id);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [pollStatus, reqInfo]);

  const handleBind = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!secret.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const preview = await adminAuthService.bindEnrollmentSecret(secret.trim());
      setReqInfo(preview);
      setSecret("");
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleRegisterPasskey = async () => {
    if (!reqInfo || !webauthnSupported) return;
    setSubmitting(true);
    setError(null);
    try {
      const { challenge_id, public_key } = await adminAuthService.getRegisterOptions(
        reqInfo.request_id,
      );
      const attestation = await startRegistration({
        optionsJSON: public_key as unknown as PublicKeyCredentialCreationOptionsJSON,
      });
      await adminAuthService.verifyRegistration({
        request_id: reqInfo.request_id,
        challenge_id,
        credential: attestation,
        credential_name: credentialName.trim() || "Admin Passkey",
      });
      setCompleted(true);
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
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-10 dark:bg-slate-950">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-sky-500/15 p-2.5 text-sky-600 dark:text-sky-400">
            <KeyRound className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-white">
              Admin Passkey Enrollment
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Bind your out-of-band enrollment code and register your authenticator
            </p>
          </div>
        </div>

        <div className="mt-6 space-y-4">
          {!webauthnSupported && (
            <ErrorBanner message="This browser does not support WebAuthn passkeys." />
          )}
          {error && <ErrorBanner message={error} />}

          {completed ? (
            <div className="space-y-4 text-center">
              <CheckCircle2 className="mx-auto h-10 w-10 text-emerald-500" />
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                Passkey Registered &amp; Account Activated
              </h2>
              <p className="text-xs text-slate-600 dark:text-slate-300">
                Your verification request has been consumed. You can now sign in without a password.
              </p>
              <Link
                to="/admin/login"
                className="inline-flex w-full items-center justify-center rounded-lg bg-purple-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-purple-500"
              >
                Continue to Admin Sign In
              </Link>
            </div>
          ) : !reqInfo ? (
            <form onSubmit={handleBind} className="space-y-4">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  Enrollment / Recovery Secret
                </label>
                <input
                  type="password"
                  required
                  value={secret}
                  onChange={(e) => setSecret(e.target.value)}
                  placeholder="Paste the out-of-band secret"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-mono dark:border-slate-700 dark:bg-slate-950"
                />
              </div>
              <button
                type="submit"
                disabled={submitting}
                className="w-full rounded-lg bg-sky-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-60"
              >
                {submitting ? "Binding session..." : "Bind Enrollment Session"}
              </button>
            </form>
          ) : (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-200 p-4 text-xs dark:border-slate-800">
                <p>
                  <span className="text-slate-500">Account:</span>{" "}
                  <strong>{reqInfo.target_email ?? reqInfo.target_username}</strong>
                </p>
                <p className="mt-1">
                  <span className="text-slate-500">Role:</span>{" "}
                  <strong className="uppercase">{reqInfo.requested_role}</strong>
                </p>
                <p className="mt-1">
                  <span className="text-slate-500">Status:</span> <strong>{reqInfo.status}</strong>
                </p>
              </div>

              {reqInfo.status === "PENDING" && (
                <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-3 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
                  <Clock className="h-4 w-4 shrink-0" />
                  <span>
                    Waiting for centralized email approval. This page checks automatically every few
                    seconds.
                  </span>
                </div>
              )}

              {(reqInfo.status === "APPROVED" || reqInfo.status === "ENROLLMENT_IN_PROGRESS") && (
                <div className="space-y-3">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                      Device / Passkey Label
                    </label>
                    <input
                      type="text"
                      maxLength={120}
                      value={credentialName}
                      onChange={(e) => setCredentialName(e.target.value)}
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                    />
                  </div>
                  <button
                    type="button"
                    disabled={submitting || !webauthnSupported}
                    onClick={() => void handleRegisterPasskey()}
                    className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
                  >
                    <Fingerprint className="h-4 w-4" />
                    {submitting ? "Waiting for device..." : "Register Passkey on This Device"}
                  </button>
                </div>
              )}

              {["REJECTED", "EXPIRED", "REVOKED"].includes(reqInfo.status) && (
                <ErrorBanner
                  message={`This enrollment request is ${reqInfo.status}. Request a new enrollment from an operator or Super Admin.`}
                />
              )}
            </div>
          )}

          <div className="pt-2 text-center text-xs text-slate-500 dark:text-slate-400">
            <Link to="/admin/login" className="hover:underline">
              Back to Admin Sign In
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
