import { useState } from "react";
import { Link } from "react-router-dom";
import { LifeBuoy, CheckCircle2 } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";

export function AdminRecovery() {
  const [email, setEmail] = useState("");
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submittedMessage, setSubmittedMessage] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await adminAuthService.requestRecovery(email.trim(), reason);
      setSubmittedMessage(res.message);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-10 dark:bg-slate-950">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-center gap-3">
          <div className="rounded-xl bg-amber-500/15 p-2.5 text-amber-600 dark:text-amber-400">
            <LifeBuoy className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-slate-900 dark:text-white">
              Admin Account Recovery
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Operator-verified passkey recovery
            </p>
          </div>
        </div>

        <div className="mt-6 space-y-4">
          {error && <ErrorBanner message={error} />}

          {submittedMessage ? (
            <div className="space-y-4">
              <div className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-xs text-emerald-900 dark:border-emerald-900/50 dark:bg-emerald-950/40 dark:text-emerald-200">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
                <p>{submittedMessage}</p>
              </div>
              <Link
                to="/admin/enroll"
                className="inline-flex w-full items-center justify-center rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
              >
                Already received a recovery secret? Enroll here
              </Link>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-4">
              <p className="text-xs leading-relaxed text-slate-600 dark:text-slate-300">
                Email approval alone cannot reset an Admin account. Submitting this form alerts the
                centralized security team so an infrastructure operator can verify your identity and
                issue an out-of-band recovery secret.
              </p>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  Admin Email
                </label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="admin@company.com"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  Reason (optional)
                </label>
                <textarea
                  rows={2}
                  maxLength={300}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Lost laptop / replaced hardware security key"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
              </div>
              <button
                type="submit"
                disabled={submitting}
                className="w-full rounded-lg bg-amber-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-amber-500 disabled:opacity-60"
              >
                {submitting ? "Submitting..." : "Notify Security Team"}
              </button>
            </form>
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
