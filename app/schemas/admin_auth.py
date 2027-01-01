from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateOrgAdminRequest(_StrictModel):
    email: EmailStr
    username: str | None = Field(default=None, min_length=2, max_length=80)
    organization_id: int = Field(gt=0)
    role: Literal["org_admin"] = "org_admin"


class CreateOrgAdminResponse(BaseModel):
    request_id: str
    user_id: int
    email: str
    organization_id: int
    requested_role: str
    status: str
    email_delivery_status: str
    expires_at: datetime
    enrollment_handoff_code: str


class VerificationTokenRequest(_StrictModel):
    token: str = Field(min_length=16, max_length=512)


class VerificationDecisionRequest(_StrictModel):
    token: str = Field(min_length=16, max_length=512)
    confirm: bool
    decision_note: str | None = Field(default=None, max_length=500)


class AdminVerificationPreviewResponse(BaseModel):
    request_id: str
    request_type: str
    target_email: str | None = None
    target_username: str | None = None
    requested_role: str
    organization_id: int | None = None
    organization_name: str | None = None
    status: str
    email_delivery_status: str
    created_at: datetime
    expires_at: datetime
    approved_at: datetime | None = None
    rejected_at: datetime | None = None
    consumed_at: datetime | None = None


class EnrollmentBindRequest(_StrictModel):
    enrollment_secret: str = Field(min_length=16, max_length=512)
    request_id: str | None = Field(default=None, max_length=64)


class PasskeyEnrollmentRequest(_StrictModel):
    credential_name: str = Field(min_length=1, max_length=120)
    request_type: Literal["REGISTER_PASSKEY", "REPLACE_PASSKEY"] = "REGISTER_PASSKEY"
    replace_credential_id: str | None = Field(default=None, max_length=512)


class PasskeyEnrollmentCreatedResponse(BaseModel):
    request_id: str
    request_type: str
    status: str
    email_delivery_status: str
    expires_at: datetime


class PasskeyRegisterOptionsRequest(_StrictModel):
    request_id: str = Field(min_length=8, max_length=64)


class WebAuthnOptionsResponse(BaseModel):
    challenge_id: str
    public_key: dict[str, Any]


class PasskeyRegisterVerifyRequest(_StrictModel):
    request_id: str = Field(min_length=8, max_length=64)
    challenge_id: str = Field(min_length=8, max_length=64)
    credential: dict[str, Any]
    credential_name: str | None = Field(default=None, min_length=1, max_length=120)


class PasskeyRegisterVerifyResponse(BaseModel):
    credential_id: str
    credential_name: str
    account_activated: bool
    status: str


class AdminLoginOptionsRequest(_StrictModel):
    email: EmailStr | None = None


class AdminLoginVerifyRequest(_StrictModel):
    challenge_id: str = Field(min_length=8, max_length=64)
    credential: dict[str, Any]


class StepUpOptionsRequest(_StrictModel):
    pass


class StepUpVerifyRequest(_StrictModel):
    challenge_id: str = Field(min_length=8, max_length=64)
    credential: dict[str, Any]


class StepUpVerifyResponse(BaseModel):
    verified: bool
    expires_in: int


class PasskeyItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    credential_id: str
    credential_name: str
    transports: list[str] = Field(default_factory=list)
    device_type: str | None = None
    backup_eligible: bool = False
    backup_state: bool = False
    created_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class PasskeyListResponse(BaseModel):
    items: list[PasskeyItem]


class PasskeyRevokeResponse(BaseModel):
    revoked: bool
    credential_id: str


class AdminProfileResponse(BaseModel):
    id: int
    username: str
    email: str | None = None
    email_verified: bool = False
    role: str
    platform_role: Literal["super_admin", "user"] = "user"
    account_status: str
    auth_policy: str
    auth_method: str
    is_active: bool
    active_passkey_count: int
    requires_backup_passkey: bool
    admin_org_ids: list[int] = Field(default_factory=list)
    last_login_at: datetime | None = None
    created_at: datetime


class AdminRecoveryRequest(_StrictModel):
    email: EmailStr
    reason: str | None = Field(default=None, max_length=300)


class AdminRecoveryResponse(BaseModel):
    accepted: bool = True
    message: str
