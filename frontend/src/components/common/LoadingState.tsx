import { Loader2 } from "lucide-react";

export function LoadingState({ message = "Loading..." }: { message?: string }) {
  return (
    <div
      role="status"
      className="flex flex-col items-center justify-center gap-3 py-12 text-slate-500 dark:text-slate-400"
    >
      <Loader2 className="h-7 w-7 animate-spin text-sky-500" />
      <p className="text-sm">{message}</p>
    </div>
  );
}
