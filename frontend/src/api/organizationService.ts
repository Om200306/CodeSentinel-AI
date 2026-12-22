import { apiClient } from "@/api/axios";
import type {
  AdminUserItem,
  EffectivePermissionsResponse,
  GitHubInstallationRepoItem,
  GitHubInstallationResponse,
  GitHubInstallationSetupUrlResponse,
  OrgCreatePayload,
  OrganizationDetailResponse,
  OrganizationItem,
  OrganizationMemberItem,
  OrganizationRepositoryItem,
  PaginatedResponse,
  PlatformRole,
  RepoConnectPayload,
  RepositoryDetailResponse,
  RepositoryMemberItem,
} from "@/types/api";

export const organizationService = {
  async getMyPermissions(): Promise<EffectivePermissionsResponse> {
    const { data } = await apiClient.get<EffectivePermissionsResponse>("/me/permissions");
    return data;
  },

  async listMyOrganizations(
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<OrganizationItem>> {
    const { data } = await apiClient.get<PaginatedResponse<OrganizationItem>>(
      "/me/organizations",
      { params: { limit, offset } },
    );
    return data;
  },

  async getOrganizationDetail(orgId: number): Promise<OrganizationDetailResponse> {
    const { data } = await apiClient.get<OrganizationDetailResponse>(
      `/organizations/${orgId}`,
    );
    return data;
  },

  async listOrgMembers(
    orgId: number,
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<OrganizationMemberItem>> {
    const { data } = await apiClient.get<PaginatedResponse<OrganizationMemberItem>>(
      `/organizations/${orgId}/members`,
      { params: { limit, offset } },
    );
    return data;
  },

  async listOrgRepositories(
    orgId: number,
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<OrganizationRepositoryItem>> {
    const { data } = await apiClient.get<PaginatedResponse<OrganizationRepositoryItem>>(
      `/organizations/${orgId}/repositories`,
      { params: { limit, offset } },
    );
    return data;
  },

  async getGitHubSetupUrl(orgId: number): Promise<GitHubInstallationSetupUrlResponse> {
    const { data } = await apiClient.get<GitHubInstallationSetupUrlResponse>(
      `/organizations/${orgId}/github/installations/setup-url`,
    );
    return data;
  },

  async linkGitHubInstallation(
    orgId: number,
    installationId: number,
    state?: string,
  ): Promise<GitHubInstallationResponse> {
    const { data } = await apiClient.post<GitHubInstallationResponse>(
      `/organizations/${orgId}/github/installations`,
      {
        installation_id: installationId,
        ...(state ? { state } : {}),
      },
    );
    return data;
  },

  async listGitHubInstallations(orgId: number): Promise<GitHubInstallationResponse[]> {
    const { data } = await apiClient.get<GitHubInstallationResponse[]>(
      `/organizations/${orgId}/github/installations`,
    );
    return data;
  },

  async listInstallationRepositories(
    orgId: number,
    installationPk: number,
  ): Promise<GitHubInstallationRepoItem[]> {
    const { data } = await apiClient.get<GitHubInstallationRepoItem[]>(
      `/organizations/${orgId}/github/installations/${installationPk}/repositories`,
    );
    return data;
  },

  // Super Admin endpoints
  async adminListOrganizations(
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<OrganizationItem>> {
    const { data } = await apiClient.get<PaginatedResponse<OrganizationItem>>(
      "/admin/organizations",
      { params: { limit, offset } },
    );
    return data;
  },

  async adminCreateOrganization(payload: OrgCreatePayload): Promise<OrganizationItem> {
    const { data } = await apiClient.post<OrganizationItem>(
      "/admin/organizations",
      payload,
    );
    return data;
  },

  async adminUpdateOrganizationStatus(
    orgId: number,
    status: "active" | "suspended",
  ): Promise<OrganizationItem> {
    const { data } = await apiClient.patch<OrganizationItem>(
      `/admin/organizations/${orgId}/status`,
      { status },
    );
    return data;
  },

  async adminConnectRepository(
    orgId: number,
    payload: RepoConnectPayload,
  ): Promise<RepositoryDetailResponse> {
    const { data } = await apiClient.post<RepositoryDetailResponse>(
      `/admin/organizations/${orgId}/repositories`,
      payload,
    );
    return data;
  },

  async adminAssignRepositoryOwner(
    orgId: number,
    repoId: number,
    payload: {
      user_id?: number;
      github_username?: string;
      previous_owner_new_role?: "developer" | "viewer";
    },
  ): Promise<RepositoryMemberItem> {
    const { data } = await apiClient.post<RepositoryMemberItem>(
      `/admin/organizations/${orgId}/repositories/${repoId}/assign-owner`,
      payload,
    );
    return data;
  },

  async adminListUsers(
    limit = 50,
    offset = 0,
  ): Promise<PaginatedResponse<AdminUserItem>> {
    const { data } = await apiClient.get<PaginatedResponse<AdminUserItem>>(
      "/admin/users",
      { params: { limit, offset } },
    );
    return data;
  },

  async adminUpdatePlatformRole(
    userId: number,
    platformRole: PlatformRole,
  ): Promise<AdminUserItem> {
    const { data } = await apiClient.patch<AdminUserItem>(
      `/admin/users/${userId}/platform-role`,
      { platform_role: platformRole },
    );
    return data;
  },

  async adminUpdateUserStatus(
    userId: number,
    isActive: boolean,
  ): Promise<AdminUserItem> {
    const { data } = await apiClient.patch<AdminUserItem>(
      `/admin/users/${userId}/status`,
      { is_active: isActive },
    );
    return data;
  },
};
