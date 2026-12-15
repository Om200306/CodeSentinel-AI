import {
  Bot,
  Cpu,
  GitFork,
  Layers,
  ListOrdered,
  Repeat,
  Sparkles,
} from "lucide-react";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import type { ReviewReportPayload } from "@/types/api";

interface IntelligenceReportSectionProps {
  report: ReviewReportPayload;
}

export function IntelligenceReportSection({
  report,
}: IntelligenceReportSectionProps) {
  const arch = report.repository_architecture;
  const telemetry = report.agent_execution;
  const crossFileBugs = report.cross_file_bugs ?? [];
  const suggestions = report.codebase_suggestions ?? [];
  const recurring = report.recurring_issues ?? [];
  const remediation = report.remediation_order ?? [];
  const observations = report.repository_observations ?? [];

  const hasArch = Boolean(arch && (arch.summary || arch.architectural_pattern));
  const hasTelemetry = Boolean(telemetry?.agents && telemetry.agents.length > 0);
  const hasAny =
    hasArch ||
    hasTelemetry ||
    crossFileBugs.length > 0 ||
    suggestions.length > 0 ||
    recurring.length > 0 ||
    remediation.length > 0;

  if (!hasAny) {
    return null;
  }

  return (
    <div className="space-y-6">
      {hasArch && arch && (
        <Card
          title="Repository Architecture Summary"
          subtitle={arch.architectural_pattern ?? "Codebase structure & tech stack"}
          action={<Layers className="h-4 w-4 text-sky-500" />}
        >
          <div className="space-y-4">
            {arch.summary && (
              <p className="text-sm text-slate-700 dark:text-slate-300">
                {arch.summary}
              </p>
            )}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              {arch.frameworks && arch.frameworks.length > 0 && (
                <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Frameworks & Stack
                  </p>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {arch.frameworks.map((fw) => (
                      <span
                        key={fw}
                        className="rounded-md bg-sky-50 px-2 py-0.5 text-xs font-medium text-sky-700 dark:bg-sky-500/15 dark:text-sky-300"
                      >
                        {fw}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {arch.languages && Object.keys(arch.languages).length > 0 && (
                <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Languages
                  </p>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {Object.entries(arch.languages).map(([lang, count]) => (
                      <span
                        key={lang}
                        className="rounded-md bg-slate-100 px-2 py-0.5 text-xs text-slate-700 dark:bg-slate-800 dark:text-slate-300"
                      >
                        {lang}: {count}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {arch.entry_points && arch.entry_points.length > 0 && (
                <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                  <p className="text-[11px] font-semibold uppercase text-slate-500">
                    Entry Points
                  </p>
                  <ul className="mt-2 space-y-1 font-mono text-xs text-slate-700 dark:text-slate-300">
                    {arch.entry_points.slice(0, 6).map((ep) => (
                      <li key={ep} className="truncate">
                        {ep}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            {observations.length > 0 && (
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 dark:border-slate-800 dark:bg-slate-950/40">
                <p className="text-[11px] font-semibold uppercase text-slate-500">
                  Repository Observations
                </p>
                <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-slate-700 dark:text-slate-300">
                  {observations.map((obs, idx) => (
                    <li key={idx}>{obs}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </Card>
      )}

      {hasTelemetry && telemetry && telemetry.agents && (
        <Card
          title="Multi-Agent Collaboration Telemetry"
          subtitle={`${telemetry.succeeded_agents ?? 0} succeeded · ${telemetry.failed_agents ?? 0} failed · ${telemetry.conflicts_resolved ?? 0} conflict(s) resolved · ${Math.round(telemetry.total_duration_ms ?? 0)} ms`}
          action={<Bot className="h-4 w-4 text-violet-500" />}
        >
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {telemetry.agents.map((agent) => (
                <div
                  key={agent.agent_name}
                  className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                      {agent.agent_name}
                    </span>
                    <StatusBadge status={agent.status} />
                  </div>
                  <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                    Findings: <span className="font-semibold text-slate-800 dark:text-slate-200">{agent.finding_count}</span>
                    {" · "}
                    {Math.round(agent.duration_ms)} ms
                  </p>
                  {agent.error && (
                    <p className="mt-1 text-[11px] text-rose-600 dark:text-rose-400">
                      {agent.error}
                    </p>
                  )}
                </div>
              ))}
            </div>
            {telemetry.token_usage &&
              (telemetry.token_usage.total_tokens ?? 0) > 0 && (
                <div className="inline-flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                  <Cpu className="h-3.5 w-3.5" />
                  <span>
                    Total LLM tokens: {telemetry.token_usage.total_tokens} (prompt{" "}
                    {telemetry.token_usage.prompt_tokens ?? 0} · completion{" "}
                    {telemetry.token_usage.completion_tokens ?? 0})
                  </span>
                </div>
              )}
          </div>
        </Card>
      )}

      {crossFileBugs.length > 0 && (
        <Card
          title="Cross-File Defects & Contract Issues"
          subtitle={`${crossFileBugs.length} cross-module findings verified via AST/dependencies`}
          action={<GitFork className="h-4 w-4 text-rose-500" />}
        >
          <div className="space-y-3">
            {crossFileBugs.map((bug, idx) => (
              <div
                key={`${bug.file_path}-${idx}`}
                className="rounded-xl border border-slate-200 bg-slate-50/60 p-4 dark:border-slate-800 dark:bg-slate-950/40"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <SeverityBadge severity={bug.severity} />
                    {bug.finding_type && (
                      <span className="rounded bg-slate-200/80 px-2 py-0.5 text-[11px] font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {bug.finding_type}
                      </span>
                    )}
                    <h4 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                      {bug.title}
                    </h4>
                  </div>
                  <code className="font-mono text-xs text-slate-600 dark:text-slate-300">
                    {bug.file_path}
                    {bug.line !== null ? `:${bug.line}` : ""}
                  </code>
                </div>
                <p className="mt-2 text-sm text-slate-700 dark:text-slate-300">
                  {bug.description}
                </p>
                {bug.related_files && bug.related_files.length > 0 && (
                  <p className="mt-1.5 font-mono text-xs text-sky-600 dark:text-sky-400">
                    Related files: {bug.related_files.join(", ")}
                    {bug.related_line ? ` (line ${bug.related_line})` : ""}
                  </p>
                )}
                {bug.evidence && (
                  <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-900 p-2.5 font-mono text-xs text-slate-100">
                    <code>{bug.evidence}</code>
                  </pre>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      {suggestions.length > 0 && (
        <Card
          title="Codebase-Aware Suggestions"
          subtitle={`${suggestions.length} convention & reuse recommendations`}
          action={<Sparkles className="h-4 w-4 text-emerald-500" />}
        >
          <div className="space-y-3">
            {suggestions.map((sug, idx) => (
              <div
                key={`${sug.file_path}-${idx}`}
                className="rounded-lg border border-slate-200 p-3 dark:border-slate-800"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                    {sug.title}
                  </span>
                  <span className="rounded bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300">
                    {sug.category}
                  </span>
                </div>
                <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                  {sug.rationale}
                </p>
                <p className="mt-1 text-xs font-medium text-slate-800 dark:text-slate-200">
                  Recommendation: {sug.recommendation}
                </p>
              </div>
            ))}
          </div>
        </Card>
      )}

      {recurring.length > 0 && (
        <Card
          title="Recurring Historical Issues"
          subtitle="Issues matched against repository review memory & revalidated on this commit"
          action={<Repeat className="h-4 w-4 text-amber-500" />}
        >
          <div className="space-y-2">
            {recurring.map((item, idx) => (
              <div
                key={idx}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/60 px-3 py-2 text-xs dark:border-amber-900/50 dark:bg-amber-950/30"
              >
                <span className="font-medium text-amber-900 dark:text-amber-200">
                  {String(item.title ?? "Recurring finding")}
                </span>
                <code className="font-mono text-amber-700 dark:text-amber-300">
                  {String(item.file_path ?? "")}
                </code>
              </div>
            ))}
          </div>
        </Card>
      )}

      {remediation.length > 0 && (
        <Card
          title="Recommended Remediation Order"
          subtitle="Prioritized by severity, security impact, cross-file scope, and recurrence"
          action={<ListOrdered className="h-4 w-4 text-sky-500" />}
        >
          <ol className="space-y-2">
            {remediation.slice(0, 10).map((step) => (
              <li
                key={step.priority}
                className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800"
              >
                <div className="flex items-start gap-2.5">
                  <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-900 text-[11px] font-bold text-white dark:bg-sky-600">
                    {step.priority}
                  </span>
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <SeverityBadge severity={step.severity} />
                      <span className="text-xs font-semibold text-slate-900 dark:text-slate-100">
                        {step.title}
                      </span>
                    </div>
                    <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                      {step.rationale}
                    </p>
                  </div>
                </div>
                <code className="font-mono text-xs text-slate-500">
                  {step.file_path}
                  {step.line !== null ? `:${step.line}` : ""}
                </code>
              </li>
            ))}
          </ol>
        </Card>
      )}
    </div>
  );
}
