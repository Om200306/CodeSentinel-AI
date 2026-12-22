import { apiClient } from "@/api/axios";
import type {
  JobResultResponse,
  JobStatus,
  JobStatusResponse,
  JobSubmissionResponse,
  PaginatedResponse,
  PullRequestReviewJobRequest,
  RepositoryReviewJobRequest,
} from "@/types/api";

export interface ListJobsParams {
  organization_id?: number;
  repository_id?: number;
  status?: JobStatus | "";
  task_type?: string;
  limit?: number;
  offset?: number;
}

export const jobService = {
  async submitRepositoryReview(
    payload: RepositoryReviewJobRequest,
  ): Promise<JobSubmissionResponse> {
    const { data } = await apiClient.post<JobSubmissionResponse>(
      "/jobs/repository-review",
      payload,
    );
    return data;
  },

  async submitPullRequestReview(
    payload: PullRequestReviewJobRequest,
  ): Promise<JobSubmissionResponse> {
    const { data } = await apiClient.post<JobSubmissionResponse>(
      "/jobs/pull-request-review",
      payload,
    );
    return data;
  },

  async listJobs(
    params: ListJobsParams = {},
  ): Promise<PaginatedResponse<JobStatusResponse>> {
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
    if (params.status) {
      queryParams.status = params.status;
    }
    if (params.task_type) {
      queryParams.task_type = params.task_type;
    }

    const { data } = await apiClient.get<PaginatedResponse<JobStatusResponse>>(
      "/jobs",
      { params: queryParams },
    );
    return data;
  },

  async getJobStatus(jobId: string): Promise<JobStatusResponse> {
    const { data } = await apiClient.get<JobStatusResponse>(`/jobs/${jobId}`);
    return data;
  },

  async getJobResult(jobId: string): Promise<JobResultResponse> {
    const { data } = await apiClient.get<JobResultResponse>(
      `/jobs/${jobId}/result`,
    );
    return data;
  },
};
