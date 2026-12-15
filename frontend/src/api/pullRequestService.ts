import { apiClient } from "@/api/axios";
import type {
  GitHubPullRequestSummary,
  PaginatedResponse,
  PullRequestHistoryItem,
} from "@/types/api";

export const pullRequestService = {
  async listPersisted(
    repositoryId: number,
    limit = 20,
    offset = 0,
  ): Promise<PaginatedResponse<PullRequestHistoryItem>> {
    const { data } = await apiClient.get<PaginatedResponse<PullRequestHistoryItem>>(
      `/history/pull-requests/${repositoryId}`,
      { params: { limit, offset } },
    );
    return data;
  },

  async listFromGitHub(
    owner: string,
    repoName: string,
    state: "open" | "closed" | "all" = "open",
    limit = 20,
  ): Promise<GitHubPullRequestSummary[]> {
    const { data } = await apiClient.post<GitHubPullRequestSummary[]>(
      "/github/pull-requests",
      { owner: owner.trim(), repo_name: repoName.trim(), state, limit },
    );
    return data;
  },
};
