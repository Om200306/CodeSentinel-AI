import { useState } from "react";
import { Check, Copy, FlaskConical, Terminal } from "lucide-react";
import { StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import type { GeneratedTest, TestExecutionHistoryItem } from "@/types/api";
import { formatDateTime } from "@/utils/formatters";

interface GeneratedTestsSectionProps {
  generatedTests: GeneratedTest[];
  testExecutions: TestExecutionHistoryItem[];
}

export function GeneratedTestsSection({
  generatedTests,
  testExecutions,
}: GeneratedTestsSectionProps) {
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);

  const handleCopy = async (code: string, idx: number) => {
    try {
      await navigator.clipboard.writeText(code);
      setCopiedIdx(idx);
      window.setTimeout(() => setCopiedIdx(null), 1500);
    } catch {
      // Clipboard API may be unavailable in restricted contexts.
    }
  };

  return (
    <div className="space-y-6">
      <Card
        title="Docker Sandbox Test Executions"
        subtitle="Isolated execution output recorded by Phase 9 runner"
        action={<Terminal className="h-4 w-4 text-slate-400" />}
      >
        {testExecutions.length === 0 ? (
          <EmptyState
            title="No test execution records"
            description="No automated test execution results were saved for this review."
          />
        ) : (
          <div className="space-y-4">
            {testExecutions.map((exec) => {
              const stdout =
                typeof exec.results.stdout === "string" ? exec.results.stdout : "";
              const stderr =
                typeof exec.results.stderr === "string" ? exec.results.stderr : "";
              const reason =
                typeof exec.results.reason === "string" ? exec.results.reason : "";

              return (
                <div
                  key={exec.id}
                  className="rounded-xl border border-slate-200 p-4 dark:border-slate-800"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <StatusBadge status={exec.status} />
                      <span className="text-xs font-medium text-slate-700 dark:text-slate-300">
                        Framework: {exec.framework}
                      </span>
                      {exec.duration_seconds !== null && (
                        <span className="text-xs text-slate-500">
                          Duration: {exec.duration_seconds}s
                        </span>
                      )}
                    </div>
                    <span className="text-xs text-slate-500">
                      {formatDateTime(exec.created_at)}
                    </span>
                  </div>

                  {reason && (
                    <p className="mt-2 text-xs text-amber-600 dark:text-amber-400">
                      {reason}
                    </p>
                  )}

                  {stdout && (
                    <div className="mt-3">
                      <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
                        Output (stdout)
                      </p>
                      <pre className="mt-1 max-h-60 overflow-auto rounded-lg bg-slate-900 p-3 font-mono text-xs text-emerald-300">
                        <code>{stdout}</code>
                      </pre>
                    </div>
                  )}

                  {stderr && (
                    <div className="mt-3">
                      <p className="text-[11px] font-semibold uppercase tracking-wider text-rose-500">
                        Errors (stderr)
                      </p>
                      <pre className="mt-1 max-h-60 overflow-auto rounded-lg bg-slate-900 p-3 font-mono text-xs text-rose-300">
                        <code>{stderr}</code>
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <Card
        title="AI-Generated Tests"
        subtitle={`${generatedTests.length} generated test cases`}
        action={<FlaskConical className="h-4 w-4 text-slate-400" />}
      >
        {generatedTests.length === 0 ? (
          <EmptyState
            title="No generated tests"
            description="No automated test cases were generated for this review."
          />
        ) : (
          <div className="space-y-4">
            {generatedTests.map((test, idx) => (
              <div
                key={`${test.file_path}-${test.test_name}-${idx}`}
                className="rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-4 py-2.5 dark:border-slate-800 dark:bg-slate-800/60">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-semibold text-slate-900 dark:text-slate-100">
                        {test.test_name}
                      </span>
                      <span className="rounded bg-sky-500/15 px-2 py-0.5 text-[11px] font-medium text-sky-700 dark:text-sky-300">
                        {test.framework}
                      </span>
                    </div>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Target: <code className="font-mono">{test.file_path}</code> ·{" "}
                      {test.description}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleCopy(test.test_code, idx)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
                  >
                    {copiedIdx === idx ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-emerald-500" />
                        Copied
                      </>
                    ) : (
                      <>
                        <Copy className="h-3.5 w-3.5" />
                        Copy
                      </>
                    )}
                  </button>
                </div>
                <pre className="overflow-x-auto bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-100">
                  <code>{test.test_code}</code>
                </pre>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
