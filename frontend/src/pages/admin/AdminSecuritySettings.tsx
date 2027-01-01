import { useCallback, useEffect, useState } from "react";
import { startAuthentication, startRegistration } from "@simplewebauthn/browser";
import type {
  PublicKeyCredentialCreationOptionsJSON,
  PublicKeyCredentialRequestOptionsJSON,
} from "@simplewebauthn/browser";
import { AlertTriangle, Clock, Fingerprint, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { Card } from "@/components/common/Card";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useToast } from "@/context/ToastContext";
import type {
  AdminProfileResponse,
  AdminVerificationPreview,
  PasskeyItem,
} from "@/types/api";
import { formatDateTime } from "@/utils/formatters";
import { formatWebAuthnError, isWebAuthnSupported } from "@/utils/webauthn";

export function AdminSecuritySettings() {
  const { showToast } = useToast();
  const [profile, setProfile] = useState<AdminProfileResponse | null>(null);
  const [passkeys, setPasskeys] = useState<PasskeyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [newLabel, setNewLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [pendingRequest, setPendingRequest] = useState<AdminVerificationPreview | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<PasskeyItem | null>(null);

  const webauthnSupported = isWebAuthnSupported();

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [me, list] = await Promise.all([
        adminAuthService.getAdminMe(),
        adminAuthService.listPasskeys(),
      ]);
      setProfile(me);
      setPasskeys(list.items);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (!pendingRequest || pendingRequest.status !== "PENDING") return;
    const timer = window.setInterval(async () => {
      try {
        const updated = await adminAuthService.getVerificationStatus(pendingRequest.request_id);
        setPendingRequest(updated);
      } catch {
        // Ignore transient poll errors.
      }
    }, 4000);
    return () => window.clearInterval(timer);
  }, [pendingRequest]);

  const performStepUp = async () => {
    const { challenge_id, public_key } = await adminAuthService.getStepUpOptions();
    const assertion = await startAuthentication({
      optionsJSON: public_key as unknown as PublicKeyCredentialRequestOptionsJSON,
    });
    await adminAuthService.verifyStepUp(challenge_id, assertion);
  };

  const handleRequestNewPasskey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newLabel.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await performStepUp();
      const created = await adminAuthService.requestPasskeyEnrollment({
        credential_name: newLabel.trim(),
        request_type: "REGISTER_PASSKEY",
      });
      const status = await adminAuthService.getVerificationStatus(created.request_id);
      setPendingRequest(status);
      showToast({
        title: "Approval requested",
        description: "Approval link sent to the centralized security mailbox.",
        variant: "success",
      });
    } catch (err) {
      setError(
        err && typeof err === "object" && "status" in err
          ? getApiErrorMessage(err)
          : formatWebAuthnError(err),
      );
    } finally {
      setBusy(false);
    }
  };

  const handleCompleteRegistration = async () => {
    if (!pendingRequest) return;
    setBusy(true);
    setError(null);
    try {
      const { challenge_id, public_key } = await adminAuthService.getRegisterOptions(
        pendingRequest.request_id,
      );
      const attestation = await startRegistration({
        optionsJSON: public_key as unknown as PublicKeyCredentialCreationOptionsJSON,
      });
      await adminAuthService.verifyRegistration({
        request_id: pendingRequest.request_id,
        challenge_id,
        credential: attestation,
        credential_name: newLabel.trim() || "Admin Passkey",
      });
      setPendingRequest(null);
      setNewLabel("");
      showToast({
        title: "Passkey added",
        description: "Your new authenticator is now active.",
        variant: "success",
      });
      await loadData();
    } catch (err) {
      setError(
        err && typeof err === "object" && "status" in err
          ? getApiErrorMessage(err)
          : formatWebAuthnError(err),
      );
    } finally {
      setBusy(false);
    }
  };

  const handleRevoke = async () => {
    if (!revokeTarget) return;
    setBusy(true);
    setError(null);
    try {
      await performStepUp();
      await adminAuthService.revokePasskey(revokeTarget.credential_id);
      showToast({
        title: "Passkey revoked",
        description: `"${revokeTarget.credential_name}" can no longer authenticate.`,
        variant: "success",
      });
      setRevokeTarget(null);
      await loadData();
    } catch (err) {
      setError(
        err && typeof err === "object" && "status" in err
          ? getApiErrorMessage(err)
          : formatWebAuthnError(err),
      );
      setRevokeTarget(null);
    } finally {
      setBusy(false);
    }
  };

  if (loading) {
    return <LoadingState message="Loading Admin security settings..." />;
  }

  return (
    <div className="space-y-6">
      {error && <ErrorBanner message={error} onRetry={() => void loadData()} />}

      {profile?.requires_backup_passkey && (
        <div className="flex items-start gap-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <p className="font-semibold">Backup Passkey Recommended</p>
            <p className="mt-0.5">
              Super Admin accounts should register at least two passkeys on independent devices or
              hardware keys to avoid lockout.
            </p>
          </div>
        </div>
      )}

      <Card
        title="Add New Passkey"
        subtitle="Requires fresh passkey verification and centralized email approval"
        action={<ShieldCheck className="h-4 w-4 text-purple-500" />}
      >
        {!pendingRequest ? (
          <form onSubmit={handleRequestNewPasskey} className="flex flex-wrap gap-3">
            <input
              type="text"
              required
              maxLength={120}
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              placeholder="Passkey label (e.g. YubiKey 5C Backup)"
              className="min-w-[240px] flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
            />
            <button
              type="submit"
              disabled={busy || !webauthnSupported}
              className="inline-flex items-center gap-1.5 rounded-lg bg-purple-600 px-4 py-2 text-xs font-semibold text-white hover:bg-purple-500 disabled:opacity-60"
            >
              <Plus className="h-3.5 w-3.5" />
              {busy ? "Verifying..." : "Add New Passkey"}
            </button>
          </form>
        ) : (
          <div className="space-y-3 text-sm">
            {pendingRequest.status === "PENDING" && (
              <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-3 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
                <Clock className="h-4 w-4 shrink-0" />
                <span>
                  Awaiting approval from the centralized security mailbox (request{" "}
                  <code className="font-mono">{pendingRequest.request_id}</code>).
                </span>
              </div>
            )}
            {(pendingRequest.status === "APPROVED" ||
              pendingRequest.status === "ENROLLMENT_IN_PROGRESS") && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleCompleteRegistration()}
                className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
              >
                <Fingerprint className="h-4 w-4" />
                {busy ? "Waiting for authenticator..." : "Register New Passkey Now"}
              </button>
            )}
            {["REJECTED", "EXPIRED", "REVOKED"].includes(pendingRequest.status) && (
              <div className="flex items-center justify-between gap-2 text-xs text-rose-600 dark:text-rose-400">
                <span>Request {pendingRequest.status}. You may start a new request.</span>
                <button
                  type="button"
                  onClick={() => setPendingRequest(null)}
                  className="rounded border border-slate-300 px-2.5 py-1 text-slate-700 dark:border-slate-700 dark:text-slate-200"
                >
                  Dismiss
                </button>
              </div>
            )}
          </div>
        )}
      </Card>

      <Card
        title="Registered Passkeys"
        subtitle={`${profile?.active_passkey_count ?? 0} active authenticator(s)`}
      >
        <div className="divide-y divide-slate-200 dark:divide-slate-800">
          {passkeys.map((pk) => {
            const isRevoked = Boolean(pk.revoked_at);
            return (
              <div key={pk.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="flex items-center gap-3">
                  <Fingerprint
                    className={`h-5 w-5 ${isRevoked ? "text-slate-400" : "text-sky-500"}`}
                  />
                  <div>
                    <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {pk.credential_name}
                      {isRevoked && (
                        <span className="ml-2 rounded bg-rose-500/15 px-1.5 py-0.5 text-[10px] uppercase text-rose-600 dark:text-rose-400">
                          Revoked
                        </span>
                      )}
                    </p>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Added {formatDateTime(pk.created_at)}
                      {pk.last_used_at ? ` · Last used ${formatDateTime(pk.last_used_at)}` : ""}
                      {pk.backup_state ? " · Synced" : ""}
                    </p>
                  </div>
                </div>
                {!isRevoked && (
                  <button
                    type="button"
                    disabled={busy || (profile?.active_passkey_count ?? 0) <= 1}
                    title={
                      (profile?.active_passkey_count ?? 0) <= 1
                        ? "Register a backup passkey before revoking this key"
                        : "Revoke passkey"
                    }
                    onClick={() => setRevokeTarget(pk)}
                    className="inline-flex items-center gap-1 rounded-lg border border-rose-200 px-2.5 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-40 dark:border-rose-900/50 dark:text-rose-300 dark:hover:bg-rose-950/40"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    Revoke
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </Card>

      <ConfirmDialog
        open={revokeTarget !== null}
        title="Revoke Passkey"
        description={`Revoke "${revokeTarget?.credential_name ?? ""}"? You will be prompted to verify with an active passkey before removal.`}
        confirmLabel="Verify & Revoke"
        onCancel={() => setRevokeTarget(null)}
        onConfirm={() => void handleRevoke()}
      />
    </div>
  );
}
