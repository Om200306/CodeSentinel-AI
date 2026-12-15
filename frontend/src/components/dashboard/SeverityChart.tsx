import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";

const SEVERITY_ORDER = [
  { key: "critical", label: "Critical", color: "#f43f5e" },
  { key: "high", label: "High", color: "#f97316" },
  { key: "medium", label: "Medium", color: "#f59e0b" },
  { key: "low", label: "Low", color: "#0ea5e9" },
  { key: "info", label: "Info", color: "#64748b" },
];

export function SeverityChart({
  distribution,
  totalFindings,
}: {
  distribution: Record<string, number>;
  totalFindings: number;
}) {
  const data = SEVERITY_ORDER.map((item) => ({
    name: item.label,
    count: distribution[item.key] ?? 0,
    color: item.color,
  }));

  return (
    <Card
      title="Findings by Severity"
      subtitle="Aggregated across all persisted code reviews"
    >
      {totalFindings === 0 ? (
        <EmptyState
          title="No findings recorded yet"
          description="Run a repository or pull request review to view severity distribution."
        />
      ) : (
        <div className="h-64 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={data} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#334155" opacity={0.25} />
              <XAxis dataKey="name" tick={{ fontSize: 12 }} />
              <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
              <Tooltip
                contentStyle={{
                  backgroundColor: "#0f172a",
                  borderColor: "#334155",
                  borderRadius: "8px",
                  color: "#f8fafc",
                }}
              />
              <Bar dataKey="count" radius={[6, 6, 0, 0]}>
                {data.map((entry) => (
                  <Cell key={entry.name} fill={entry.color} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  );
}
