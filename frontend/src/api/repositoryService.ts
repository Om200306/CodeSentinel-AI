import { apiClient } from "@/api/axios";
import type {
  CreateInvitationPayload,
  GitHubBranch,
  GitHubRepoDetail,
  InvitationItem,
  OwnershipTransferResponse,
  PaginatedResponse,
  RepoConnectPayload,
  RepoSettingsPayload,
  RepositoryDetailResponse,
  RepositoryHistoryItem,
  RepositoryMemberItem,
  TransferOwnershipPayload,
} from "@/types/api";

export const repositoryService = {
  async listRegistered(
    limit = 20,
    offset = 0,
    organizationId?: number,
  ): Promise<PaginatedResponse<RepositoryHistoryItem>> {
    const params: Record<string, number> = { limit, offset };
    if (organizationId !== undefined) {
      params.organization_id = organizationId;
    }
    const { data } = await apiClient.get<PaginatedResponse<RepositoryHistoryItem>>(
      "/history/repositories",
      { params },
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

  // Multi-tenant repository RBAC endpoints
  async listAccessible(params?: {
    organization_id?: number;
    role?: string;
    status?: string;
    limit?: number;
    offset?: number;
  }): Promise<PaginatedResponse<RepositoryDetailResponse>> {
    const { data } = await apiClient.get<PaginatedResponse<RepositoryDetailResponse>>(
      "/repositories",
      { params: { limit: 50, offset: 0, ...params } },
    );
    return data;
  },

  async connectToOrganization(
    orgId: number,
    payload: RepoConnectPayload,
  ): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.post<RepositoryDetailResponse>(
      `/organizations/${orgId}/repositories`,
      payload,
    );
    return data;
  },

  async getRepositoryDetail(repoId: number): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.get<RepositoryDetailResponse>(
      `/repositories/${repoId}`,
    );
    return data;
  },

  async updateSettings(
    repoId: number,
    payload: RepoSettingsPayload,
  ): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.patch<RepositoryDetailResponse>(
      `/repositories/${repoId}/settings`,
      payload,
    );
    return data;
  },

  async archiveRepository(
    repoId: number,
    reason?: string,
  ): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.post<RepositoryDetailResponse>(
      `/repositories/${repoId}/archive`,
      reason ? { reason } : {},
    );
    return data;
  },

  async disconnectRepository(repoId: number): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.delete<RepositoryDetailResponse>(
      `/repositories/${repoId}`,
    );
    return data;
  },

  async transferOwnership(
    repoId: number,
    payload: TransferOwnershipPayload,
  ): Promise<OwnershipTransferResponse> {
    const { data } = await apiClient.post<OwnershipTransferResponse>(
      `/repositories/${repoId}/transfer-ownership`,
      payload,
    );
    return data;
  },

  async listMembers(
    repoId: number,
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<RepositoryMemberItem>> {
    const { data } = await apiClient.get<PaginatedResponse<RepositoryMemberItem>>(
      `/repositories/${repoId}/members`,
      { params: { limit, offset } },
    );
    return data;
  },

  async updateMemberRole(
    repoId: number,
    userId: number,
    role: "developer" | "viewer",
  ): Promise<RepositoryMemberItem> {
    const { data } = await apiClient.patch<RepositoryMemberItem>(
      `/repositories/${repoId}/members/${userId}`,
      { role },
    );
    return data;
  },

  async removeMember(
    repoId: number,
    userId: number,
  ): Promise<{ removed: boolean; repository_id: number; user_id: number }> {
    const { data } = await apiClient.delete<{
      removed: boolean;
      repository_id: number;
      user_id: number;
    }>(`/repositories/${repoId}/members/${userId}`);
    return data;
  },

  async createInvitation(
    repoId: number,
    payload: CreateInvitationPayload,
  ): Promise<InvitationItem> {
    const { data } = await apiClient.post<InvitationItem>(
      `/repositories/${repoId}/members/invitations`,
      payload,
    );
    return data;
  },

  async listInvitations(
    repoId: number,
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<InvitationItem>> {
    const { data } = await apiClient.get<PaginatedResponse<InvitationItem>>(
      `/repositories/${repoId}/invitations`,
      { params: { limit, offset } },
    );
    return data;
  },

  async cancelInvitation(
    repoId: number,
    invitationId: number,
  ): Promise<InvitationItem> {
    const { data } = await apiClient.post<InvitationItem>(
      `/repositories/${repoId}/invitations/${invitationId}/cancel`,
    );
    return data;
  },

  async resendInvitation(
    repoId: number,
    invitationId: number,
  ): Promise<InvitationItem> {
    const { data } = await apiClient.post<InvitationItem>(
      `/repositories/${repoId}/invitations/${invitationId}/resend`,
    );
    return data;
  },
};
