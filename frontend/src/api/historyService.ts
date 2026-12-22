import { apiClient } from "@/api/axios";
import type {
  DashboardSummaryResponse,
  PaginatedResponse,
  ReviewDetailResponse,
  ReviewHistoryItem,
} from "@/types/api";

export interface ListReviewsParams {
  organization_id?: number;
  repository_id?: number;
  pull_request_id?: number;
  review_type?: string;
  status?: string;
  limit?: number;
  offset?: number;
}

export const historyService = {
  async getDashboardSummary(organizationId?: number): Promise<DashboardSummaryResponse> {
    const { data } = await apiClient.get<DashboardSummaryResponse>(
      "/history/dashboard",
      organizationId !== undefined ? { params: { organization_id: organizationId } } : undefined,
    );
    return data;
  },

  async listReviews(
    params: ListReviewsParams = {},
  ): Promise<PaginatedResponse<ReviewHistoryItem>> {
    const queryParams: Record<string, string | number> = {
      limit: params.limit ?? 20,
      offset: params.offset ?? 0,
    };
    if (params.organization_id !== undefined) {
      queryParams.organization_id = params.organization_id;
    }
    if (params.repository_id !== undefined) {
      queryParams.repository_id = params.repository_id;
    }
    if (params.pull_request_id !== undefined) {
      queryParams.pull_request_id = params.pull_request_id;
    }
    if (params.review_type) {
      queryParams.review_type = params.review_type;
    }
    if (params.status) {
      queryParams.status = params.status;
    }

    const { data } = await apiClient.get<PaginatedResponse<ReviewHistoryItem>>(
      "/history/reviews",
      { params: queryParams },
    );
    return data;
  },

  async listPullRequestReviews(
    pullRequestId: number,
    limit = 20,
    offset = 0,
  ): Promise<PaginatedResponse<ReviewHistoryItem>> {
    const { data } = await apiClient.get<PaginatedResponse<ReviewHistoryItem>>(
      `/history/reviews/${pullRequestId}`,
      { params: { limit, offset } },
    );
    return data;
  },

  async getReviewDetail(reviewId: number): Promise<ReviewDetailResponse> {
    const { data } = await apiClient.get<ReviewDetailResponse>(
      `/history/review/${reviewId}`,
    );
    return data;
  },
};
