import { apiClient } from "@/api/axios";
import type {
  InvitationAcceptResponse,
  InvitationPreviewResponse,
} from "@/types/api";

export const invitationService = {
  async listPending(): Promise<InvitationPreviewResponse[]> {
    const { data } = await apiClient.get<InvitationPreviewResponse[]>(
      "/invitations/pending",
    );
    return data;
  },

  async previewByToken(token: string): Promise<InvitationPreviewResponse> {
    const { data } = await apiClient.get<InvitationPreviewResponse>(
      `/invitations/${encodeURIComponent(token)}`,
    );
    return data;
  },

  async acceptByToken(token: string): Promise<InvitationAcceptResponse> {
    const { data } = await apiClient.post<InvitationAcceptResponse>(
      `/invitations/${encodeURIComponent(token)}/accept`,
    );
    return data;
  },

  async acceptById(invitationId: number): Promise<InvitationAcceptResponse> {
    const { data } = await apiClient.post<InvitationAcceptResponse>(
      `/invitations/by-id/${invitationId}/accept`,
    );
    return data;
  },
};
