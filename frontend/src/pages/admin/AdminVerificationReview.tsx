import { useEffect, useState } from "react";
import { CheckCircle2, ShieldAlert, XCircle } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import type { AdminVerificationPreview } from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

function readTokenFromHash(): string {
  if (typeof window === "undefined") return "";
  const hash = window.location.hash || "";
  const params = new URLSearchParams(hash.startsWith("#") ? hash.slice(1) : hash);
  return (params.get("token") || "").trim();
}

export function AdminVerificationReview() {
  const [token] = useState<string>(() => readTokenFromHash());
  const [preview, setPreview] = useState<AdminVerificationPreview | null>(null);
  const [loading, setLoading] = useState(Boolean(token));
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [pendingAction, setPendingAction] = useState<"approve" | "reject" | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!token) return;
    // Strip sensitive approval token from browser URL bar/history after state is initialized.
    if (window.location.hash) {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    let active = true;
    adminAuthService
      .previewVerification(token)
      .then((data) => {
        if (active) setPreview(data);
      })
      .catch((err) => {
        if (active) setError(getApiErrorMessage(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token]);

  const executeDecision = async (action: "approve" | "reject") => {
    setSubmitting(true);
    setError(null);
    try {
      const updated =
        action === "approve"
          ? await adminAuthService.approveVerification(token, note)
          : await adminAuthService.rejectVerification(token, note);
      setPreview(updated);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setSubmitting(false);
      setPendingAction(null);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-10 dark:bg-slate-950">
      <div className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-amber-500/15 p-2.5 text-amber-600 dark:text-amber-400">
            <ShieldAlert className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-white">
              Admin Verification Review
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Centralized approval authority — no passkey is registered on this device.
            </p>
          </div>
        </div>

        <div className="mt-6 space-y-4">
          {!token && (
            <ErrorBanner message="Missing approval token. Open the complete link from the centralized security mailbox." />
          )}
          {loading && <LoadingState message="Loading request details..." />}
          {error && <ErrorBanner message={error} />}

          {preview && (
            <>
              <dl className="divide-y divide-slate-200 rounded-xl border border-slate-200 text-sm dark:divide-slate-800 dark:border-slate-800">
                <div className="flex justify-between gap-3 px-4 py-2.5">
                  <dt className="text-slate-500 dark:text-slate-400">Operation</dt>
                  <dd className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100">
                    {preview.request_type}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 px-4 py-2.5">
                  <dt className="text-slate-500 dark:text-slate-400">Target Admin Email</dt>
                  <dd className="font-medium text-slate-900 dark:text-slate-100">
                    {preview.target_email ?? preview.target_username ?? "—"}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 px-4 py-2.5">
                  <dt className="text-slate-500 dark:text-slate-400">Requested Role</dt>
                  <dd className="font-semibold uppercase text-purple-600 dark:text-purple-400">
                    {preview.requested_role}
                  </dd>
                </div>
                {preview.organization_name && (
                  <div className="flex justify-between gap-3 px-4 py-2.5">
                    <dt className="text-slate-500 dark:text-slate-400">Organization</dt>
                    <dd className="font-medium text-slate-900 dark:text-slate-100">
                      {preview.organization_name}
                    </dd>
                  </div>
                )}
                <div className="flex justify-between gap-3 px-4 py-2.5">
                  <dt className="text-slate-500 dark:text-slate-400">Status</dt>
                  <dd className="font-semibold text-slate-900 dark:text-slate-100">
                    {preview.status}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 px-4 py-2.5">
                  <dt className="text-slate-500 dark:text-slate-400">Expires At</dt>
                  <dd className="text-xs text-slate-700 dark:text-slate-300">
                    {formatDateTime(preview.expires_at)}
                  </dd>
                </div>
              </dl>

              {preview.status === "PENDING" ? (
                <div className="space-y-3">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                      Optional Note (recorded in audit log)
                    </label>
                    <input
                      type="text"
                      maxLength={500}
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder="Verified out-of-band via Slack/ticket..."
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                    />
                  </div>
                  <div className="flex gap-3">
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => setPendingAction("approve")}
                      className="flex flex-1 items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-500 disabled:opacity-60"
                    >
                      <CheckCircle2 className="h-4 w-4" />
                      Approve
                    </button>
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() => setPendingAction("reject")}
                      className="flex flex-1 items-center justify-center gap-2 rounded-lg bg-rose-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-rose-500 disabled:opacity-60"
                    >
                      <XCircle className="h-4 w-4" />
                      Reject
                    </button>
                  </div>
                </div>
              ) : (
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-700 dark:border-slate-800 dark:bg-slate-800/50 dark:text-slate-200">
                  This verification request is <strong>{preview.status}</strong>. No further approval
                  action is available.
                </div>
              )}
            </>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={pendingAction !== null}
        title={pendingAction === "approve" ? "Confirm Approval" : "Confirm Rejection"}
        description={
          pendingAction === "approve"
            ? "Approve this administrative request? The intended administrator will then complete passkey registration in their own bound session."
            : "Reject this administrative request? The token will be permanently invalidated."
        }
        confirmLabel={pendingAction === "approve" ? "Yes, Approve" : "Yes, Reject"}
        onCancel={() => setPendingAction(null)}
        onConfirm={() => {
          if (pendingAction) void executeDecision(pendingAction);
        }}
      />
    </div>
  );
}
