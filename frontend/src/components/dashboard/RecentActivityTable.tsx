import { Link } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { SeverityBadge, StatusBadge } from "@/components/common/Badge";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";
import type { RecentReviewActivityItem } from "@/types/api";
import { formatDateTime, shortSha } from "@/utils/formatters";

export function RecentActivityTable({
  reviews,
}: {
  reviews: RecentReviewActivityItem[];
}) {
  return (
    <Card
      title="Recent Review Activity"
      subtitle="Latest completed and published code reviews"
      action={
        <Link
          to="/history"
          className="inline-flex items-center gap-1 text-xs font-medium text-sky-600 hover:underline dark:text-sky-400"
        >
          View all history
          <ArrowRight className="h-3.5 w-3.5" />
        </Link>
      }
    >
      {reviews.length === 0 ? (
        <EmptyState
          title="No recent reviews"
          description="Submit a repository or pull request review to populate activity."
        />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-xs uppercase text-slate-500 dark:border-slate-800 dark:text-slate-400">
                <th className="py-2.5 pr-4 font-medium">Target</th>
                <th className="py-2.5 pr-4 font-medium">Type</th>
                <th className="py-2.5 pr-4 font-medium">Commit</th>
                <th className="py-2.5 pr-4 font-medium">Risk</th>
                <th className="py-2.5 pr-4 font-medium">Findings</th>
                <th className="py-2.5 pr-4 font-medium">Status</th>
                <th className="py-2.5 pr-4 font-medium">Date</th>
                <th className="py-2.5 text-right font-medium">Report</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
              {reviews.map((item) => (
                <tr
                  key={item.id}
                  className="hover:bg-slate-50 dark:hover:bg-slate-800/40"
                >
                  <td className="py-3 pr-4">
                    <div className="font-medium text-slate-900 dark:text-slate-100">
                      {item.repository_full_name ?? "Repository"}
                    </div>
                    <div className="text-xs text-slate-500 dark:text-slate-400">
                      {item.pull_request_number
                        ? `PR #${item.pull_request_number}: ${item.pull_request_title ?? ""}`
                        : `Branch: ${item.branch ?? "main"}`}
                    </div>
                  </td>
                  <td className="py-3 pr-4 text-xs capitalize text-slate-600 dark:text-slate-300">
                    {item.review_type.replace("_", " ")}
                  </td>
                  <td className="py-3 pr-4 font-mono text-xs text-slate-600 dark:text-slate-300">
                    {shortSha(item.head_sha)}
                  </td>
                  <td className="py-3 pr-4">
                    <SeverityBadge severity={item.overall_risk} />
                  </td>
                  <td className="py-3 pr-4 text-slate-700 dark:text-slate-300">
                    {item.total_findings}
                  </td>
                  <td className="py-3 pr-4">
                    <StatusBadge status={item.status} />
                  </td>
                  <td className="py-3 pr-4 text-xs text-slate-500 dark:text-slate-400">
                    {formatDateTime(item.created_at)}
                  </td>
                  <td className="py-3 text-right">
                    <Link
                      to={`/reviews/${item.id}`}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
                    >
                      Open
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
