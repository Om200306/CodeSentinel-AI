import { apiClient } from "@/api/axios";
import type {
  GitHubConnectionResponse,
  HealthResponse,
  PRReviewApprovalRequest,
  PRReviewPublishResponse,
  ReviewDetailResponse,
} from "@/types/api";

export const reviewService = {
  async getReviewDetail(reviewId: number): Promise<ReviewDetailResponse> {
    const { data } = await apiClient.get<ReviewDetailResponse>(
      `/history/review/${reviewId}`,
    );
    return data;
  },

  async publishReview(
    payload: PRReviewApprovalRequest,
  ): Promise<PRReviewPublishResponse> {
    const { data } = await apiClient.post<PRReviewPublishResponse>(
      "/github/pull-request/publish-review",
      payload,
    );
    return data;
  },

  async getGitHubConnection(): Promise<GitHubConnectionResponse> {
    const { data } = await apiClient.get<GitHubConnectionResponse>(
      "/github/connection",
    );
    return data;
  },

  async getHealthStatus(): Promise<HealthResponse> {
    const { data } = await apiClient.get<HealthResponse>("/health");
    return data;
  },
};
