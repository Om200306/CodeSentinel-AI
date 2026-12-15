import type { ReactNode } from "react";

interface StatCardProps {
  label: string;
  value: number | string;
  helper?: string;
  icon: ReactNode;
  accentClass?: string;
}

export function StatCard({
  label,
  value,
  helper,
  icon,
  accentClass = "bg-sky-500/10 text-sky-600 dark:text-sky-400",
}: StatCardProps) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-800 dark:bg-slate-900">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-500 dark:text-slate-400">
            {label}
          </p>
          <p className="mt-2 text-2xl font-bold text-slate-900 dark:text-white">
            {value}
          </p>
          {helper && (
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              {helper}
            </p>
          )}
        </div>
        <div className={`rounded-lg p-2.5 ${accentClass}`}>{icon}</div>
      </div>
    </div>
  );
}
