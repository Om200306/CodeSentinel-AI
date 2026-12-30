import { useState } from "react";
import { Check, Copy, ShieldPlus, X } from "lucide-react";
import { adminAuthService } from "@/api/adminAuthService";
import { getApiErrorMessage } from "@/api/axios";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import type { CreateOrgAdminResponse, OrganizationItem } from "@/types/api";

interface CreateOrgAdminModalProps {
  organizations: OrganizationItem[];
  defaultOrgId?: number | null;
  onClose: () => void;
  onCreated?: (res: CreateOrgAdminResponse) => void;
}

export function CreateOrgAdminModal({
  organizations,
  defaultOrgId,
  onClose,
  onCreated,
}: CreateOrgAdminModalProps) {
  const [orgId, setOrgId] = useState<string>(
    defaultOrgId ? String(defaultOrgId) : organizations[0] ? String(organizations[0].id) : "",
  );
  const [email, setEmail] = useState("");
  const [username, setUsername] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CreateOrgAdminResponse | null>(null);
  const [copied, setCopied] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const numericOrg = Number(orgId);
    if (!Number.isInteger(numericOrg) || numericOrg <= 0 || !email.trim()) {
      setError("Select an active organization and enter a valid Admin email address.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const res = await adminAuthService.createOrgAdmin({
        organization_id: numericOrg,
        email: email.trim(),
        ...(username.trim() ? { username: username.trim() } : {}),
        role: "org_admin",
      });
      setResult(res);
      onCreated?.(res);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleCopy = async () => {
    if (!result) return;
    await navigator.clipboard.writeText(result.enrollment_handoff_code);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 px-4">
      <div className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white p-6 shadow-xl dark:border-slate-800 dark:bg-slate-900">
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="rounded-lg bg-purple-500/15 p-2 text-purple-600 dark:text-purple-400">
              <ShieldPlus className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-base font-semibold text-slate-900 dark:text-white">
                Create Organization Admin
              </h3>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Approval link is sent exclusively to the centralized security mailbox.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="mt-5">
          {error && <ErrorBanner message={error} />}

          {!result ? (
            <form onSubmit={handleSubmit} className="mt-3 space-y-4">
              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  Organization
                </label>
                <select
                  value={orgId}
                  onChange={(e) => setOrgId(e.target.value)}
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                >
                  {organizations.map((org) => (
                    <option key={org.id} value={org.id}>
                      {org.name} ({org.slug})
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  New Admin Email
                </label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="org-admin@company.com"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-300">
                  Display Username (optional)
                </label>
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="acme-admin"
                  className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-950"
                />
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded-lg border border-slate-200 px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  className="rounded-lg bg-purple-600 px-4 py-2 text-xs font-semibold text-white hover:bg-purple-500 disabled:opacity-60"
                >
                  {submitting ? "Submitting..." : "Request Approval"}
                </button>
              </div>
            </form>
          ) : (
            <div className="space-y-4">
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-3.5 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
                <p className="font-semibold">One-Time Enrollment Handoff Code</p>
                <p className="mt-1">
                  Share this code with <strong>{result.email}</strong> via an out-of-band trusted
                  channel (never via email). It will not be shown again.
                </p>
                <div className="mt-2.5 flex items-center gap-2">
                  <code className="flex-1 break-all rounded bg-white/80 px-2.5 py-2 font-mono text-[11px] text-slate-900 dark:bg-slate-900 dark:text-slate-100">
                    {result.enrollment_handoff_code}
                  </code>
                  <button
                    type="button"
                    onClick={() => void handleCopy()}
                    className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-amber-400 px-2.5 py-2 font-medium hover:bg-amber-100 dark:border-amber-700 dark:hover:bg-amber-900/40"
                  >
                    {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                    {copied ? "Copied" : "Copy"}
                  </button>
                </div>
              </div>

              <dl className="space-y-1.5 text-xs text-slate-600 dark:text-slate-300">
                <div className="flex justify-between">
                  <dt>Request ID</dt>
                  <dd className="font-mono">{result.request_id}</dd>
                </div>
                <div className="flex justify-between">
                  <dt>Status</dt>
                  <dd className="font-semibold">{result.status}</dd>
                </div>
                <div className="flex justify-between">
                  <dt>Email Delivery</dt>
                  <dd>{result.email_delivery_status}</dd>
                </div>
              </dl>

              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={onClose}
                  className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 dark:bg-sky-600 dark:hover:bg-sky-500"
                >
                  Done
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
