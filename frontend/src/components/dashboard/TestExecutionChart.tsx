import {
  Cell,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
} from "recharts";
import { Card } from "@/components/common/Card";
import { EmptyState } from "@/components/common/EmptyState";

interface TestExecutionChartProps {
  passed: number;
  failed: number;
  skipped: number;
}

export function TestExecutionChart({
  passed,
  failed,
  skipped,
}: TestExecutionChartProps) {
  const total = passed + failed + skipped;
  const data = [
    { name: "Passed", value: passed, color: "#10b981" },
    { name: "Failed / Error", value: failed, color: "#f43f5e" },
    { name: "Skipped", value: skipped, color: "#64748b" },
  ].filter((item) => item.value > 0);

  return (
    <Card
      title="Sandbox Test Executions"
      subtitle="Phase 9 Docker pytest execution outcomes"
    >
      {total === 0 ? (
        <EmptyState
          title="No test executions yet"
          description="Sandbox test outcomes will appear here once reviews generate and run tests."
        />
      ) : (
        <div className="h-64 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <PieChart>
              <Pie
                data={data}
                dataKey="value"
                nameKey="name"
                innerRadius={52}
                outerRadius={84}
                paddingAngle={3}
              >
                {data.map((entry) => (
                  <Cell key={entry.name} fill={entry.color} />
                ))}
              </Pie>
              <Tooltip
                contentStyle={{
                  backgroundColor: "#0f172a",
                  borderColor: "#334155",
                  borderRadius: "8px",
                  color: "#f8fafc",
                }}
              />
              <Legend verticalAlign="bottom" height={32} />
            </PieChart>
          </ResponsiveContainer>
        </div>
      )}
    </Card>
  );
}
