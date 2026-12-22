import { useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { CheckCircle2, Mail, RefreshCw } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { invitationService } from "@/api/invitationService";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { useTenant } from "@/context/TenantContext";
import { useToast } from "@/context/ToastContext";
import type { InvitationPreviewResponse } from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

export function Invitations() {
  const [searchParams] = useSearchParams();
  const tokenParam = searchParams.get("token")?.trim() || "";
  const navigate = useNavigate();
  const { refreshTenantData, setActiveOrgId } = useTenant();
  const { showToast } = useToast();

  const [pending, setPending] = useState<InvitationPreviewResponse[]>([]);
  const [tokenPreview, setTokenPreview] = useState<InvitationPreviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [accepting, setAccepting] = useState(false);

  const loadInvitations = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const items = await invitationService.listPending();
      setPending(items);
      if (tokenParam) {
        const preview = await invitationService.previewByToken(tokenParam);
        setTokenPreview(preview);
      } else {
        setTokenPreview(null);
      }
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [tokenParam]);

  useEffect(() => {
    void loadInvitations();
  }, [loadInvitations]);

  const handleAcceptToken = async () => {
    if (!tokenParam) return;
    setAccepting(true);
    try {
      const res = await invitationService.acceptByToken(tokenParam);
      await refreshTenantData();
      setActiveOrgId(res.organization_id);
      showToast({
        title: "Invitation accepted",
        description: `Joined repository with ${res.role} access.`,
        variant: "success",
      });
      navigate(`/repositories/${res.repository_id}`, { replace: true });
    } catch (err) {
      showToast({
        title: "Could not accept invitation",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setAccepting(false);
    }
  };

  const handleAcceptById = async (invitationId: number) => {
    setAccepting(true);
    try {
      const res = await invitationService.acceptById(invitationId);
      await refreshTenantData();
      setActiveOrgId(res.organization_id);
      showToast({
        title: "Invitation accepted",
        description: `Joined repository with ${res.role} access.`,
        variant: "success",
      });
      navigate(`/repositories/${res.repository_id}`);
    } catch (err) {
      showToast({
        title: "Could not accept invitation",
        description: getApiErrorMessage(err),
        variant: "error",
      });
    } finally {
      setAccepting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">
            Repository Invitations
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Review pending repository access invitations bound to your GitHub identity or verified email.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadInvitations()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {loading && <LoadingState message="Checking invitations..." />}
      {error && <ErrorBanner message={error} onRetry={() => void loadInvitations()} />}

      {!loading && tokenPreview && (
        <Card
          title="Invitation Details"
          subtitle={`${tokenPreview.organization_name} · ${tokenPreview.repository_full_name}`}
        >
          <div className="space-y-3 text-sm">
            <p>
              Assigned Role:{" "}
              <span className="rounded bg-sky-500/15 px-2 py-0.5 text-xs font-semibold uppercase text-sky-700 dark:text-sky-300">
                {tokenPreview.role}
              </span>
            </p>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              Status: {tokenPreview.status} · Expires {formatDateTime(tokenPreview.expires_at)}
            </p>
            {tokenPreview.identity_match_reason && (
              <p className="rounded border border-amber-200 bg-amber-50 p-2.5 text-xs text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200">
                {tokenPreview.identity_match_reason}
              </p>
            )}
            <button
              type="button"
              disabled={!tokenPreview.can_accept || accepting}
              onClick={() => void handleAcceptToken()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-50"
            >
              <CheckCircle2 className="h-4 w-4" />
              {accepting ? "Accepting..." : "Accept Invitation"}
            </button>
          </div>
        </Card>
      )}

      {!loading && pending.length === 0 && !tokenPreview ? (
        <EmptyState
          title="No pending invitations"
          description="When a repository owner invites your GitHub username or verified email, it will appear here."
          icon={<Mail className="h-8 w-8 text-slate-400" />}
        />
      ) : (
        !loading &&
        pending.length > 0 && (
          <Card title="Pending Invitations" subtitle={`${pending.length} awaiting your response`}>
            <div className="space-y-3">
              {pending.map((inv) => (
                <div
                  key={inv.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                >
                  <div>
                    <p className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {inv.repository_full_name}
                    </p>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      {inv.organization_name} · Role:{" "}
                      <span className="uppercase font-medium">{inv.role}</span> · Expires{" "}
                      {formatDateTime(inv.expires_at)}
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={!inv.can_accept || accepting}
                    onClick={() => void handleAcceptById(inv.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500 disabled:opacity-50"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    Accept
                  </button>
                </div>
              ))}
            </div>
          </Card>
        )
      )}
    </div>
  );
}
