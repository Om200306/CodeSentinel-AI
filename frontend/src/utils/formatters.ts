import type { AIReviewFindingReport, FindingHistoryItem } from "@/types/api";

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export function shortSha(sha: string | null | undefined): string {
  if (!sha) {
    return "—";
  }
  return sha.length > 7 ? sha.slice(0, 7) : sha;
}

export function splitFullName(fullName: string): { owner: string; repoName: string } {
  const parts = fullName.split("/").filter(Boolean);
  if (parts.length >= 2) {
    return { owner: parts[0], repoName: parts[1] };
  }
  return { owner: "", repoName: fullName };
}

export function findEvidenceForFinding(
  finding: FindingHistoryItem,
  aiReportFindings: AIReviewFindingReport[] | undefined,
): string | null {
  if (!aiReportFindings || finding.source !== "ai") {
    return null;
  }
  const match = aiReportFindings.find(
    (item) =>
      item.file_path === finding.file_path &&
      item.title === finding.title &&
      (item.line ?? null) === (finding.line ?? null),
  );
  return match?.evidence ?? null;
}
