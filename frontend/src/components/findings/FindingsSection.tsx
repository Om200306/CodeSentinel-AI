import { useMemo, useState } from "react";
import { FileCode2, Filter, Lightbulb, Search } from "lucide-react";
import { SeverityBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import type { AIReviewFindingReport, FindingHistoryItem } from "@/types/api";
import { findEvidenceForFinding } from "@/utils/formatters";

interface FindingsSectionProps {
  staticFindings: FindingHistoryItem[];
  aiFindings: FindingHistoryItem[];
  aiReportFindings?: AIReviewFindingReport[];
}

export function FindingsSection({
  staticFindings,
  aiFindings,
  aiReportFindings,
}: FindingsSectionProps) {
  const allFindings = useMemo(
    () => [...aiFindings, ...staticFindings],
    [aiFindings, staticFindings],
  );

  const [severityFilter, setSeverityFilter] = useState("all");
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [sourceFilter, setSourceFilter] = useState("all");
  const [fileQuery, setFileQuery] = useState("");

  const categories = useMemo(() => {
    const set = new Set<string>();
    for (const f of allFindings) {
      if (f.category) set.add(f.category.toLowerCase());
    }
    return Array.from(set).sort();
  }, [allFindings]);

  const filtered = useMemo(() => {
    const query = fileQuery.trim().toLowerCase();
    return allFindings.filter((f) => {
      if (severityFilter !== "all" && f.severity.toLowerCase() !== severityFilter) {
        return false;
      }
      if (categoryFilter !== "all" && f.category.toLowerCase() !== categoryFilter) {
        return false;
      }
      if (sourceFilter !== "all" && f.source.toLowerCase() !== sourceFilter) {
        return false;
      }
      if (query && !f.file_path.toLowerCase().includes(query)) {
        return false;
      }
      return true;
    });
  }, [allFindings, severityFilter, categoryFilter, sourceFilter, fileQuery]);

  return (
    <Card
      title="Findings"
      subtitle={`${filtered.length} of ${allFindings.length} findings shown (${staticFindings.length} static · ${aiFindings.length} AI)`}
    >
      <div className="mb-5 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="relative">
          <Filter className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
          <select
            aria-label="Filter by severity"
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            className="w-full rounded-lg border border-slate-200 bg-white pl-8 pr-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          >
            <option value="all">All Severities</option>
            <option value="critical">Critical</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
            <option value="info">Info</option>
          </select>
        </div>

        <select
          aria-label="Filter by category"
          value={categoryFilter}
          onChange={(e) => setCategoryFilter(e.target.value)}
          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        >
          <option value="all">All Categories</option>
          {categories.map((cat) => (
            <option key={cat} value={cat}>
              {cat}
            </option>
          ))}
        </select>

        <select
          aria-label="Filter by source"
          value={sourceFilter}
          onChange={(e) => setSourceFilter(e.target.value)}
          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
        >
          <option value="all">All Sources (Static + AI)</option>
          <option value="ai">AI Findings Only</option>
          <option value="static">Static Findings Only</option>
        </select>

        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-400" />
          <input
            type="search"
            value={fileQuery}
            onChange={(e) => setFileQuery(e.target.value)}
            placeholder="Filter by file path..."
            className="w-full rounded-lg border border-slate-200 bg-white pl-8 pr-3 py-2 text-xs text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
        </div>
      </div>

      {filtered.length === 0 ? (
        <EmptyState
          title="No findings match current filters"
          description={
            allFindings.length === 0
              ? "No static or AI issues were detected in this review."
              : "Try clearing or relaxing the severity, category, or file path filters."
          }
        />
      ) : (
        <div className="space-y-4">
          {filtered.map((finding) => {
            const evidence = findEvidenceForFinding(finding, aiReportFindings);
            const matchedAiMeta = aiReportFindings?.find(
              (item) =>
                item.file_path === finding.file_path &&
                item.title.toLowerCase() === finding.title.toLowerCase(),
            );
            return (
              <article
                key={finding.id}
                className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 dark:border-slate-800 dark:bg-slate-950/50"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <SeverityBadge severity={finding.severity} />
                      <span className="rounded-md bg-slate-200/80 px-2 py-0.5 text-[11px] font-medium uppercase text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {finding.source}
                        {finding.tool ? ` · ${finding.tool}` : ""}
                      </span>
                      <span className="rounded-md border border-slate-200 px-2 py-0.5 text-[11px] text-slate-600 dark:border-slate-700 dark:text-slate-300">
                        {finding.category}
                      </span>
                      {matchedAiMeta?.agent_name && (
                        <span className="rounded-md bg-violet-50 px-2 py-0.5 text-[11px] font-medium text-violet-700 dark:bg-violet-500/15 dark:text-violet-300">
                          {matchedAiMeta.agent_name}
                        </span>
                      )}
                      {matchedAiMeta?.is_recurring && (
                        <span className="rounded-md bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">
                          Recurring x{matchedAiMeta.recurrence_count ?? 2}
                        </span>
                      )}
                      {finding.confidence !== null && (
                        <span className="text-[11px] text-slate-500 dark:text-slate-400">
                          Confidence: {Math.round(finding.confidence * 100)}%
                        </span>
                      )}
                    </div>
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {finding.title}
                    </h3>
                  </div>

                  <div className="inline-flex items-center gap-1.5 rounded-md bg-white px-2.5 py-1 font-mono text-xs text-slate-600 border border-slate-200 dark:border-slate-800 dark:bg-slate-900 dark:text-slate-300">
                    <FileCode2 className="h-3.5 w-3.5 text-slate-400" />
                    <span>
                      {finding.file_path}
                      {finding.line !== null ? `:${finding.line}` : ""}
                    </span>
                  </div>
                </div>

                <p className="mt-2.5 whitespace-pre-wrap text-sm text-slate-700 dark:text-slate-300">
                  {finding.description}
                </p>

                {matchedAiMeta?.related_files && matchedAiMeta.related_files.length > 0 && (
                  <p className="mt-1.5 font-mono text-xs text-sky-600 dark:text-sky-400">
                    Related files: {matchedAiMeta.related_files.join(", ")}
                  </p>
                )}

                {evidence && (
                  <div className="mt-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 dark:text-slate-400">
                      Evidence
                    </p>
                    <pre className="mt-1 overflow-x-auto rounded-lg border border-slate-200 bg-slate-900 p-3 font-mono text-xs text-slate-100 dark:border-slate-800">
                      <code>{evidence}</code>
                    </pre>
                  </div>
                )}

                {finding.recommendation && (
                  <div className="mt-3 flex items-start gap-2 rounded-lg border border-sky-200/70 bg-sky-50/70 p-3 text-xs text-sky-900 dark:border-sky-900/50 dark:bg-sky-950/40 dark:text-sky-200">
                    <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-sky-500" />
                    <div>
                      <span className="font-semibold">Recommendation: </span>
                      <span className="whitespace-pre-wrap">
                        {finding.recommendation}
                      </span>
                    </div>
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </Card>
  );
}
