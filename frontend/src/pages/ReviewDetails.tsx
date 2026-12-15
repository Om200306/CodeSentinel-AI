import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ExternalLink, Sparkles } from "lucide-react";
import { getApiErrorMessage } from "@/api/axios";
import { reviewService } from "@/api/reviewService";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { ErrorBanner } from "@/components/common/ErrorBanner";
import { LoadingState } from "@/components/common/LoadingState";
import { FindingsSection } from "@/components/findings/FindingsSection";
import { IntelligenceReportSection } from "@/components/reviews/IntelligenceReportSection";
import { PublishReviewPanel } from "@/components/reviews/PublishReviewPanel";
import { GeneratedTestsSection } from "@/components/tests/GeneratedTestsSection";
import type { ReviewDetailResponse } from "@/types/api";
import { formatDateTime, shortSha } from "@/utils/formatters";

export function ReviewDetails() {
  const { reviewId } = useParams<{ reviewId: string }>();
  const [review, setReview] = useState<ReviewDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadReview = useCallback(async () => {
    const id = Number(reviewId);
    if (!Number.isFinite(id) || id <= 0) {
      setError("Invalid review ID.");
      setLoading(false);
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const data = await reviewService.getReviewDetail(id);
      setReview(data);
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [reviewId]);

  useEffect(() => {
    void loadReview();
  }, [loadReview]);

  if (loading) {
    return <LoadingState message="Loading review report..." />;
  }

  if (error) {
    return <ErrorBanner message={error} onRetry={loadReview} />;
  }

  if (!review) {
    return null;
  }

  const totalFindings =
    review.static_findings.length + review.ai_findings.length;
  const severityCounts = review.report.severity_counts ?? {};
  const optimizations = review.report.optimization_suggestions ?? [];
  const generatedTests = review.report.generated_tests ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/history"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100"
        >
          <ArrowLeft className="h-4 w-4" />
          Back to Review History
        </Link>
        {review.pull_request && (
          <a
            href={review.pull_request.html_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-xs font-medium text-sky-600 hover:underline dark:text-sky-400"
          >
            PR #{review.pull_request.number}: {review.pull_request.title}
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        )}
      </div>

      <Card
        title={`Review Report #${review.id}`}
        subtitle={`Created ${formatDateTime(review.created_at)} · Commit ${shortSha(review.head_sha)}`}
        action={
          <div className="flex items-center gap-2">
            <SeverityBadge severity={review.overall_risk} />
            <StatusBadge status={review.status} />
          </div>
        }
      >
        <div className="space-y-4">
          <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-700 dark:text-slate-300">
            {review.summary || "No summary provided."}
          </p>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
              <p className="text-[11px] uppercase text-slate-500">Total Findings</p>
              <p className="mt-1 text-lg font-bold">{totalFindings}</p>
            </div>
            {(["critical", "high", "medium", "low", "info"] as const).map(
              (sev) => (
                <div
                  key={sev}
                  className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                >
                  <p className="text-[11px] uppercase text-slate-500">{sev}</p>
                  <p className="mt-1 text-lg font-bold">
                    {severityCounts[sev] ??
                      [...review.static_findings, ...review.ai_findings].filter(
                        (f) => f.severity.toLowerCase() === sev,
                      ).length}
                  </p>
                </div>
              ),
            )}
          </div>
        </div>
      </Card>

      <IntelligenceReportSection report={review.report} />

      <FindingsSection
        staticFindings={review.static_findings}
        aiFindings={review.ai_findings}
        aiReportFindings={review.report.ai_findings}
      />

      {optimizations.length > 0 && (
        <Card
          title="Optimization Suggestions"
          subtitle={`${optimizations.length} performance & quality improvements`}
          action={<Sparkles className="h-4 w-4 text-amber-500" />}
        >
          <div className="space-y-4">
            {optimizations.map((opt, idx) => (
              <div
                key={`${opt.file_path}-${idx}`}
                className="rounded-xl border border-slate-200 p-4 dark:border-slate-800"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                    {opt.title}
                  </h3>
                  <code className="font-mono text-xs text-slate-500">
                    {opt.file_path}
                  </code>
                </div>
                <p className="mt-1.5 whitespace-pre-wrap text-sm text-slate-700 dark:text-slate-300">
                  {opt.explanation}
                </p>
                {opt.suggested_code && (
                  <pre className="mt-3 overflow-x-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-100">
                    <code>{opt.suggested_code}</code>
                  </pre>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      <GeneratedTestsSection
        generatedTests={generatedTests}
        testExecutions={review.test_executions}
      />

      <PublishReviewPanel review={review} onPublished={loadReview} />
    </div>
  );
}
