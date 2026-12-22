import { apiClient } from "@/api/axios";
import type {
  CrossFileAnalysisResult,
  RepositoryArchitectureResponse,
  SemanticSearchRequest,
  SemanticSearchResponse,
} from "@/types/api";

export const intelligenceService = {
  async getRepositoryArchitecture(
    repositoryId: number,
    branch = "main",
  ): Promise<RepositoryArchitectureResponse> {
    const { data } = await apiClient.get<RepositoryArchitectureResponse>(
      `/intelligence/repositories/${repositoryId}/architecture`,
      { params: { branch } },
    );
    return data;
  },

  async semanticSearch(
    payload: SemanticSearchRequest,
  ): Promise<SemanticSearchResponse> {
    const { data } = await apiClient.post<SemanticSearchResponse>(
      "/intelligence/search",
      payload,
    );
    return data;
  },

  async runCrossFileReview(payload: {
    repository_id?: number;
    owner: string;
    repo_name: string;
    branch?: string;
    focus_files?: string[];
  }): Promise<CrossFileAnalysisResult> {
    const { data } = await apiClient.post<CrossFileAnalysisResult>(
      "/intelligence/cross-file-review",
      payload,
    );
    return data;
  },
};
