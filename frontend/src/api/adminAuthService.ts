import { apiClient, setAccessToken, setAuthMethod } from "@/api/axios";
import type {
  AdminProfileResponse,
  AdminRecoveryResponse,
  AdminVerificationPreview,
  CreateOrgAdminPayload,
  CreateOrgAdminResponse,
  LogoutResponse,
  PasskeyEnrollmentCreatedResponse,
  PasskeyListResponse,
  PasskeyRegisterVerifyResponse,
  PasskeyRevokeResponse,
  StepUpVerifyResponse,
  TokenResponse,
  WebAuthnOptionsResponse,
} from "@/types/api";

export const adminAuthService = {
  async getLoginOptions(email?: string): Promise<WebAuthnOptionsResponse> {
    const body = email && email.trim() ? { email: email.trim() } : {};
    const { data } = await apiClient.post<WebAuthnOptionsResponse>(
      "/admin/auth/login/options",
      body,
    );
    return data;
  },

  async verifyLogin(
    challengeId: string,
    credential: unknown,
  ): Promise<TokenResponse> {
    const { data } = await apiClient.post<TokenResponse>(
      "/admin/auth/login/verify",
      { challenge_id: challengeId, credential },
    );
    setAccessToken(data.access_token);
    setAuthMethod("passkey");
    return data;
  },

  async getStepUpOptions(): Promise<WebAuthnOptionsResponse> {
    const { data } = await apiClient.post<WebAuthnOptionsResponse>(
      "/admin/auth/step-up/options",
      {},
    );
    return data;
  },

  async verifyStepUp(
    challengeId: string,
    credential: unknown,
  ): Promise<StepUpVerifyResponse> {
    const { data } = await apiClient.post<StepUpVerifyResponse>(
      "/admin/auth/step-up/verify",
      { challenge_id: challengeId, credential },
    );
    return data;
  },

  async refreshAdminSession(): Promise<TokenResponse> {
    const { data } = await apiClient.post<TokenResponse>("/admin/auth/refresh");
    setAccessToken(data.access_token);
    return data;
  },

  async logoutAdmin(): Promise<LogoutResponse> {
    try {
      const { data } = await apiClient.post<LogoutResponse>("/admin/auth/logout");
      return data;
    } finally {
      setAccessToken(null);
      setAuthMethod("github_oauth");
    }
  },

  async getAdminMe(): Promise<AdminProfileResponse> {
    const { data } = await apiClient.get<AdminProfileResponse>("/admin/auth/me");
    setAuthMethod("passkey");
    return data;
  },

  async requestRecovery(
    email: string,
    reason?: string,
  ): Promise<AdminRecoveryResponse> {
    const { data } = await apiClient.post<AdminRecoveryResponse>(
      "/admin/auth/recovery/request",
      {
        email: email.trim(),
        ...(reason && reason.trim() ? { reason: reason.trim() } : {}),
      },
    );
    return data;
  },

  async createOrgAdmin(
    payload: CreateOrgAdminPayload,
  ): Promise<CreateOrgAdminResponse> {
    const { data } = await apiClient.post<CreateOrgAdminResponse>(
      "/admin/users",
      payload,
    );
    return data;
  },

  async previewVerification(token: string): Promise<AdminVerificationPreview> {
    const { data } = await apiClient.post<AdminVerificationPreview>(
      "/admin/verification/preview",
      { token },
    );
    return data;
  },

  async approveVerification(
    token: string,
    decisionNote?: string,
  ): Promise<AdminVerificationPreview> {
    const { data } = await apiClient.post<AdminVerificationPreview>(
      "/admin/verification/approve",
      {
        token,
        confirm: true,
        ...(decisionNote && decisionNote.trim()
          ? { decision_note: decisionNote.trim() }
          : {}),
      },
    );
    return data;
  },

  async rejectVerification(
    token: string,
    decisionNote?: string,
  ): Promise<AdminVerificationPreview> {
    const { data } = await apiClient.post<AdminVerificationPreview>(
      "/admin/verification/reject",
      {
        token,
        confirm: true,
        ...(decisionNote && decisionNote.trim()
          ? { decision_note: decisionNote.trim() }
          : {}),
      },
    );
    return data;
  },

  async getVerificationStatus(
    requestId: string,
  ): Promise<AdminVerificationPreview> {
    const { data } = await apiClient.get<AdminVerificationPreview>(
      "/admin/verification/status",
      { params: { request_id: requestId } },
    );
    return data;
  },

  async bindEnrollmentSecret(
    enrollmentSecret: string,
    requestId?: string,
  ): Promise<AdminVerificationPreview> {
    const { data } = await apiClient.post<AdminVerificationPreview>(
      "/admin/passkeys/enrollment/bind",
      {
        enrollment_secret: enrollmentSecret.trim(),
        ...(requestId && requestId.trim() ? { request_id: requestId.trim() } : {}),
      },
    );
    return data;
  },

  async requestPasskeyEnrollment(payload: {
    credential_name: string;
    request_type: "REGISTER_PASSKEY" | "REPLACE_PASSKEY";
    replace_credential_id?: string;
  }): Promise<PasskeyEnrollmentCreatedResponse> {
    const { data } = await apiClient.post<PasskeyEnrollmentCreatedResponse>(
      "/admin/passkeys/enrollment/request",
      payload,
    );
    return data;
  },

  async getRegisterOptions(requestId: string): Promise<WebAuthnOptionsResponse> {
    const { data } = await apiClient.post<WebAuthnOptionsResponse>(
      "/admin/passkeys/register/options",
      { request_id: requestId },
    );
    return data;
  },

  async verifyRegistration(payload: {
    request_id: string;
    challenge_id: string;
    credential: unknown;
    credential_name?: string;
  }): Promise<PasskeyRegisterVerifyResponse> {
    const { data } = await apiClient.post<PasskeyRegisterVerifyResponse>(
      "/admin/passkeys/register/verify",
      payload,
    );
    return data;
  },

  async listPasskeys(): Promise<PasskeyListResponse> {
    const { data } = await apiClient.get<PasskeyListResponse>("/admin/passkeys");
    return data;
  },

  async revokePasskey(credentialId: string): Promise<PasskeyRevokeResponse> {
    const { data } = await apiClient.delete<PasskeyRevokeResponse>(
      `/admin/passkeys/${encodeURIComponent(credentialId)}`,
    );
    return data;
  },
};
