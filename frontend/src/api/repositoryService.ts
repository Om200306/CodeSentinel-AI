import { apiClient } from "@/api/axios";
import type {
  GitHubBranch,
  GitHubRepoDetail,
  PaginatedResponse,
  RepositoryHistoryItem,
} from "@/types/api";

export const repositoryService = {
  async listRegistered(
    limit = 20,
    offset = 0,
  ): Promise<PaginatedResponse<RepositoryHistoryItem>> {
    const { data } = await apiClient.get<PaginatedResponse<RepositoryHistoryItem>>(
      "/history/repositories",
      { params: { limit, offset } },
    );
    return data;
  },

  async registerRepository(
    owner: string,
    repoName: string,
  ): Promise<RepositoryHistoryItem> {
    const { data } = await apiClient.post<RepositoryHistoryItem>(
      "/history/repositories",
      { owner: owner.trim(), repo_name: repoName.trim() },
    );
    return data;
  },

  async getGitHubRepoDetail(
    owner: string,
    repoName: string,
  ): Promise<GitHubRepoDetail> {
    const { data } = await apiClient.post<GitHubRepoDetail>("/github/repository", {
      owner: owner.trim(),
      repo_name: repoName.trim(),
    });
    return data;
  },

  async getBranches(owner: string, repoName: string): Promise<GitHubBranch[]> {
    const { data } = await apiClient.post<GitHubBranch[]>("/github/branches", {
      owner: owner.trim(),
      repo_name: repoName.trim(),
    });
    return data;
  },
};
