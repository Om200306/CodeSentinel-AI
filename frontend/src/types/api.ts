export type JobStatus =
  | "PENDING"
  | "STARTED"
  | "PROGRESS"
  | "SUCCESS"
  | "FAILURE"
  | "RETRY";

export type ReviewEvent = "COMMENT" | "APPROVE" | "REQUEST_CHANGES";

export type ReviewMemoryStatus =
  | "open"
  | "recurring"
  | "addressed"
  | "dismissed"
  | "accepted";

export interface HealthResponse {
  status: string;
}

export interface GitHubConnectionResponse {
  github_user_id: number;
  username: string;
  name: string | null;
  status: string;
}

export interface GitHubRepoDetail {
  github_repo_id: number;
  name: string;
  full_name: string;
  description: string | null;
  language: string | null;
  private: boolean;
  default_branch: string;
  stars: number;
  url: string;
}

export interface GitHubBranch {
  branch_name: string;
  protected: boolean;
}

export interface GitHubPullRequestSummary {
  github_repo_id: number;
  number: number;
  title: string;
  state: string;
  base_branch: string;
  head_branch: string;
  head_sha: string;
  html_url: string;
  reviewed: boolean;
  pull_request_id: number | null;
  latest_review_id: number | null;
  latest_review_status: string | null;
}

export interface RepositoryHistoryItem {
  id: number;
  user_id: number;
  github_repo_id: number;
  name: string;
  full_name: string;
  html_url: string;
  created_at: string;
  pull_request_count: number;
}

export interface PaginatedResponse<T> {
  total: number;
  limit: number;
  offset: number;
  items: T[];
}

export interface PullRequestHistoryItem {
  id: number;
  repository_id: number;
  number: number;
  title: string;
  state: string;
  base_branch: string;
  head_branch: string;
  head_sha: string;
  html_url: string;
  created_at: string;
}

export interface ReviewHistoryItem {
  id: number;
  pull_request_id: number | null;
  repository_id: number | null;
  review_type: string;
  branch: string | null;
  head_sha: string;
  status: string;
  overall_risk: string;
  summary: string | null;
  github_review_id: number | null;
  github_review_url: string | null;
  published_at: string | null;
  created_at: string;
  repository_full_name: string | null;
  pull_request_number: number | null;
  pull_request_title: string | null;
}

export interface FindingHistoryItem {
  id: number;
  source: string;
  tool: string | null;
  rule_id: string | null;
  file_path: string;
  category: string;
  severity: string;
  title: string;
  description: string;
  line: number | null;
  confidence: number | null;
  recommendation: string | null;
}

export interface ReviewCommentHistoryItem {
  id: number;
  file_path: string;
  line: number;
  severity: string;
  body: string;
  github_comment_id: number | null;
  status: string;
}

export interface TestExecutionHistoryItem {
  id: number;
  framework: string;
  status: string;
  duration_seconds: number | null;
  results: Record<string, unknown>;
  created_at: string;
}

export interface OptimizationSuggestion {
  file_path: string;
  title: string;
  explanation: string;
  suggested_code: string | null;
}

export interface GeneratedTest {
  file_path: string;
  framework: string;
  test_name: string;
  description: string;
  test_code: string;
}

export interface AIReviewFindingReport {
  category: string;
  severity: string;
  confidence: number;
  title: string;
  description: string;
  file_path: string;
  line: number | null;
  evidence: string;
  recommendation: string;
  agent_name?: string;
  source?: string;
  finding_type?: string | null;
  related_files?: string[];
  related_line?: number | null;
  symbol?: string | null;
  is_recurring?: boolean;
  recurrence_count?: number;
}

export interface RepositoryArchitectureReport {
  repository?: string;
  branch?: string;
  commit_sha?: string;
  architectural_pattern?: string | null;
  languages?: Record<string, number>;
  frameworks?: string[];
  key_directories?: string[];
  entry_points?: string[];
  summary?: string;
}

export interface AgentTelemetryItem {
  agent_name: string;
  status: string;
  duration_ms: number;
  finding_count: number;
  token_usage?: Record<string, number>;
  error?: string | null;
}

export interface AgentExecutionReport {
  agents?: AgentTelemetryItem[];
  succeeded_agents?: number;
  failed_agents?: number;
  conflicts_resolved?: number;
  total_duration_ms?: number;
  token_usage?: Record<string, number>;
  observations?: string[];
}

export interface RemediationStep {
  priority: number;
  severity: string;
  category: string;
  title: string;
  file_path: string;
  line: number | null;
  rationale: string;
}

export interface CodebaseSuggestion {
  title: string;
  category: string;
  file_path: string;
  affected_files: string[];
  existing_components: string[];
  rationale: string;
  evidence: string;
  recommendation: string;
}

export interface ReviewReportPayload {
  total_files?: number;
  total_findings?: number;
  severity_counts?: Record<string, number>;
  security_issues?: number;
  static_bug_issues?: number;
  quality_issues?: number;
  ai_findings?: AIReviewFindingReport[];
  static_findings?: Record<string, unknown>[];
  summary?: string;
  overall_risk?: string;
  optimization_suggestions?: OptimizationSuggestion[];
  generated_tests?: GeneratedTest[];
  test_execution_results?: Record<string, unknown>;
  errors?: string[];
  // Phase 13 intelligent report extensions
  repository_architecture?: RepositoryArchitectureReport;
  repository_observations?: string[];
  cross_file_bugs?: AIReviewFindingReport[];
  security_findings_detailed?: AIReviewFindingReport[];
  performance_findings?: AIReviewFindingReport[];
  architecture_recommendations?: AIReviewFindingReport[];
  codebase_suggestions?: CodebaseSuggestion[];
  recurring_issues?: Record<string, unknown>[];
  agent_execution?: AgentExecutionReport;
  remediation_order?: RemediationStep[];
}

export interface ReviewDetailResponse {
  id: number;
  pull_request_id: number | null;
  repository_id: number | null;
  review_type: string;
  branch: string | null;
  head_sha: string;
  status: string;
  overall_risk: string;
  summary: string | null;
  github_review_id: number | null;
  github_review_url: string | null;
  published_at: string | null;
  created_at: string;
  pull_request: PullRequestHistoryItem | null;
  static_findings: FindingHistoryItem[];
  ai_findings: FindingHistoryItem[];
  review_comments: ReviewCommentHistoryItem[];
  test_executions: TestExecutionHistoryItem[];
  report: ReviewReportPayload;
}

export interface RecentReviewActivityItem {
  id: number;
  review_type: string;
  repository_id: number | null;
  repository_full_name: string | null;
  pull_request_id: number | null;
  pull_request_number: number | null;
  pull_request_title: string | null;
  branch: string | null;
  head_sha: string;
  status: string;
  overall_risk: string;
  total_findings: number;
  created_at: string;
}

export interface DashboardSummaryResponse {
  total_repositories: number;
  total_pull_requests: number;
  total_reviews: number;
  total_findings: number;
  critical_high_findings: number;
  severity_distribution: Record<string, number>;
  passed_test_executions: number;
  failed_test_executions: number;
  skipped_test_executions: number;
  recent_reviews: RecentReviewActivityItem[];
}

export interface RepositoryReviewJobRequest {
  repository_id?: number;
  owner: string;
  repo_name: string;
  branch?: string;
  enable_multi_agent?: boolean;
}

export interface PullRequestReviewJobRequest {
  repository_id?: number;
  owner: string;
  repo_name: string;
  pull_number: number;
  enable_multi_agent?: boolean;
}

export interface JobSubmissionResponse {
  job_id: string;
  status: JobStatus;
  message: string;
  task_type: string;
  deduplicated: boolean;
}

export interface JobStatusResponse {
  job_id: string;
  task_type: string;
  status: JobStatus;
  current_stage: string | null;
  progress: number | null;
  error_message: string | null;
  review_id: number | null;
  repository_id: number | null;
  pull_request_id: number | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface JobResultResponse {
  job_id: string;
  task_type: string;
  status: JobStatus;
  current_stage: string | null;
  progress: number | null;
  message: string;
  error_message: string | null;
  review_id: number | null;
  result: Record<string, unknown> | null;
  review: ReviewDetailResponse | null;
}

export interface PRReviewCommentInput {
  file_path: string;
  line: number;
  side: "RIGHT";
  severity: string;
  title: string;
  body: string;
  suggestion?: string | null;
}

export interface PRReviewApprovalRequest {
  owner: string;
  repo_name: string;
  pull_number: number;
  event: ReviewEvent;
  body: string;
  comments: PRReviewCommentInput[];
  head_sha: string;
  db_review_id?: number | null;
}

export interface PRReviewPublishResponse {
  review_id: number;
  review_url: string;
  state: string;
  submitted_at: string | null;
  db_review_id: number | null;
  db_status: string | null;
}

// Phase 13 Intelligence & Memory API types

export interface CodebaseConventions {
  architectural_pattern: string;
  naming_conventions: Record<string, string>;
  reusable_components: Array<Record<string, unknown>>;
  shared_utilities: string[];
  service_singletons: string[];
}

export interface RepositoryArchitectureResponse {
  repository_id: number;
  full_name: string;
  branch: string;
  commit_sha: string;
  languages: Record<string, number>;
  frameworks: string[];
  key_directories: string[];
  entry_points: string[];
  components: Record<string, string[]>;
  architecture_summary: string;
  conventions: CodebaseConventions;
  dependency_edges_count: number;
}

export interface RetrievedCodeChunk {
  repository_name: string;
  branch: string;
  commit_sha: string;
  file_path: string;
  language: string;
  class_name: string | null;
  function_name: string | null;
  start_line: number;
  end_line: number;
  content: string;
  score: number;
}

export interface SemanticSearchRequest {
  repository_id?: number;
  repository_name?: string;
  branch?: string;
  commit_sha: string;
  query: string;
  focus_files?: string[];
  top_k?: number;
}

export interface SemanticSearchResponse {
  repository_name: string;
  commit_sha: string;
  query: string;
  total: number;
  results: RetrievedCodeChunk[];
}

export interface CrossFileFinding {
  finding_type: string;
  category: string;
  severity: string;
  confidence: number;
  title: string;
  description: string;
  file_path: string;
  line: number | null;
  related_files: string[];
  related_line: number | null;
  symbol: string | null;
  evidence: string;
  recommendation: string;
  source: string;
}

export interface CrossFileAnalysisResult {
  cross_file_findings: CrossFileFinding[];
  conventions: CodebaseConventions;
  codebase_recommendations: CodebaseSuggestion[];
  analyzed_relationships: number;
}

export interface ReviewMemoryItem {
  id: number;
  repository_id: number;
  last_review_id: number | null;
  fingerprint: string;
  file_path: string;
  category: string;
  severity: string;
  title: string;
  description: string;
  recommendation: string | null;
  evidence_snippet: string | null;
  line: number | null;
  commit_sha: string | null;
  status: string;
  occurrence_count: number;
  is_recurring: boolean;
  resolution_note: string | null;
  first_seen_at: string;
  last_seen_at: string;
  updated_at: string;
}

export interface ReviewMemoryListResponse {
  repository_id: number;
  full_name: string;
  memory_enabled: boolean;
  total: number;
  limit: number;
  offset: number;
  items: ReviewMemoryItem[];
}

export interface RepositoryMemorySettingsResponse {
  repository_id: number;
  full_name: string;
  memory_enabled: boolean;
}

export interface ClearMemoryResponse {
  repository_id: number;
  deleted_count: number;
  message: string;
}


export type UserRole = "admin" | "developer" | "viewer";
export type PlatformRole = "super_admin" | "user";
export type RepoRole = "owner" | "developer" | "viewer";

export interface AuthenticatedUser {
  id: number;
  github_user_id: number | null;
  username: string;
  email: string | null;
  email_verified?: boolean;
  avatar_url: string | null;
  role: UserRole;
  platform_role?: PlatformRole;
  account_status?: string;
  auth_policy?: string;
  auth_method?: string;
  is_active: boolean;
  has_github_token: boolean;
  last_login_at: string | null;
  created_at: string;
}

export interface OAuthLoginResponse {
  authorization_url: string;
  state: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: AuthenticatedUser;
}

export interface LogoutResponse {
  logged_out: boolean;
  message: string;
}


export interface OrganizationItem {
  id: number;
  name: string;
  slug: string;
  status: string;
  created_by_user_id: number;
  settings: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  my_org_role?: string;
  accessible_repository_count?: number;
}

export interface OrganizationDetailResponse extends OrganizationItem {
  my_org_role: string;
  accessible_repository_count: number;
  member_count: number;
}

export interface OrganizationMemberItem {
  id: number;
  organization_id: number;
  user_id: number;
  username: string;
  email: string | null;
  avatar_url: string | null;
  role: string;
  status: string;
  joined_at: string;
}

export interface OrganizationRepositoryItem {
  id: number;
  organization_id: number;
  owner_user_id: number | null;
  github_repo_id: number;
  name: string;
  full_name: string;
  html_url: string;
  is_private: boolean;
  memory_enabled: boolean;
  status: string;
  my_role: string;
  created_at: string;
  updated_at: string;
}

export interface RepositoryDetailResponse {
  id: number;
  organization_id: number;
  organization_name: string | null;
  owner_user_id: number;
  github_installation_id: number | null;
  github_repo_id: number;
  name: string;
  full_name: string;
  html_url: string;
  is_private: boolean;
  memory_enabled: boolean;
  status: string;
  settings: Record<string, unknown>;
  my_role: RepoRole | string;
  created_at: string;
  updated_at: string;
}

export interface RepositoryMemberItem {
  id: number;
  organization_id: number;
  repository_id: number;
  user_id: number;
  username: string;
  email: string | null;
  avatar_url: string | null;
  role: RepoRole | string;
  assigned_by_user_id: number | null;
  created_at: string;
  updated_at: string;
}

export interface OwnershipTransferResponse {
  repository_id: number;
  organization_id: number;
  previous_owner_user_id: number;
  previous_owner_new_role: string;
  new_owner_user_id: number;
  transferred_at: string;
}

export interface GitHubInstallationResponse {
  id: number;
  organization_id: number;
  installation_id: number;
  account_login: string;
  account_type: string;
  status: string;
  permissions: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface GitHubInstallationSetupUrlResponse {
  setup_url: string;
  state: string;
}

export interface GitHubInstallationRepoItem {
  github_repo_id: number;
  name: string;
  full_name: string;
  html_url: string;
  private: boolean;
  default_branch: string | null;
  already_connected: boolean;
}

export interface InvitationItem {
  id: number;
  organization_id: number;
  repository_id: number;
  role: RepoRole | string;
  invited_github_username: string | null;
  invited_github_user_id: number | null;
  invited_email: string | null;
  status: string;
  invited_by_user_id: number | null;
  accepted_by_user_id: number | null;
  expires_at: string;
  accepted_at: string | null;
  created_at: string;
  invitation_url: string | null;
  email_dispatched: boolean;
}

export interface InvitationPreviewResponse {
  id: number;
  organization_id: number;
  organization_name: string;
  repository_id: number;
  repository_full_name: string;
  role: RepoRole | string;
  invited_github_username: string | null;
  invited_email: string | null;
  status: string;
  expires_at: string;
  can_accept: boolean;
  identity_match_reason: string | null;
}

export interface InvitationAcceptResponse {
  accepted: boolean;
  invitation_id: number;
  organization_id: number;
  repository_id: number;
  role: string;
  accepted_at: string;
}

export interface RepoPermissionSummary {
  organization_id: number;
  role: string;
  status: string;
  permissions: string[];
}

export interface EffectivePermissionsResponse {
  user_id: number;
  username: string;
  platform_role: PlatformRole;
  is_super_admin: boolean;
  organizations: Record<number, string>;
  repositories: Record<number, RepoPermissionSummary>;
}

export interface AdminUserItem {
  id: number;
  github_user_id: number | null;
  username: string;
  email: string | null;
  email_verified: boolean;
  avatar_url: string | null;
  role: string;
  platform_role: PlatformRole;
  account_status?: string;
  auth_policy?: string;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string;
}

export interface OrgCreatePayload {
  name: string;
  slug: string;
  settings?: Record<string, unknown>;
}

export interface RepoConnectPayload {
  owner: string;
  repo_name: string;
  initial_owner_user_id?: number;
  initial_owner_github_username?: string;
  github_installation_id?: number;
}

export interface RepoSettingsPayload {
  memory_enabled?: boolean;
  allow_developer_pr_publish?: boolean;
  auto_review_prs?: boolean;
}

export interface TransferOwnershipPayload {
  new_owner_user_id: number;
  previous_owner_new_role: "developer" | "viewer";
}

export interface CreateInvitationPayload {
  role: "developer" | "viewer";
  github_username?: string;
  email?: string;
}

export interface AuditLogItem {
  id: number;
  actor_user_id: number | null;
  actor_username: string | null;
  organization_id: number | null;
  repository_id: number | null;
  action: string;
  target_type: string;
  target_id: string;
  metadata: Record<string, unknown>;
  ip_address: string | null;
  request_id: string | null;
  created_at: string;
}

export interface PaginatedAuditLogsResponse {
  total: number;
  limit: number;
  offset: number;
  items: AuditLogItem[];
}

export interface SecurityReadinessCheckItem {
  id: string;
  label: string;
  status: "pass" | "warn" | "fail";
  severity: "critical" | "high" | "medium" | "low";
  detail: string;
}

export interface SecurityReadinessResponse {
  environment: string;
  ready_for_external_users: boolean;
  audit_log_retention_days: number;
  private_repo_data_retention_days: number;
  checks: SecurityReadinessCheckItem[];
}

// Passwordless Admin Passkey Authentication & Centralized Verification
export interface WebAuthnOptionsResponse {
  challenge_id: string;
  public_key: Record<string, unknown>;
}

export interface StepUpVerifyResponse {
  verified: boolean;
  expires_in: number;
}

export interface CreateOrgAdminPayload {
  email: string;
  username?: string;
  organization_id: number;
  role: "org_admin";
}

export interface CreateOrgAdminResponse {
  request_id: string;
  user_id: number;
  email: string;
  organization_id: number;
  requested_role: string;
  status: string;
  email_delivery_status: string;
  expires_at: string;
  enrollment_handoff_code: string;
}

export interface AdminVerificationPreview {
  request_id: string;
  request_type: string;
  target_email: string | null;
  target_username: string | null;
  requested_role: string;
  organization_id: number | null;
  organization_name: string | null;
  status: string;
  email_delivery_status: string;
  created_at: string;
  expires_at: string;
  approved_at: string | null;
  rejected_at: string | null;
  consumed_at: string | null;
}

export interface PasskeyEnrollmentCreatedResponse {
  request_id: string;
  request_type: string;
  status: string;
  email_delivery_status: string;
  expires_at: string;
}

export interface PasskeyRegisterVerifyResponse {
  credential_id: string;
  credential_name: string;
  account_activated: boolean;
  status: string;
}

export interface PasskeyItem {
  id: number;
  credential_id: string;
  credential_name: string;
  transports: string[];
  device_type: string | null;
  backup_eligible: boolean;
  backup_state: boolean;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface PasskeyListResponse {
  items: PasskeyItem[];
}

export interface PasskeyRevokeResponse {
  revoked: boolean;
  credential_id: string;
}

export interface AdminProfileResponse {
  id: number;
  username: string;
  email: string | null;
  email_verified: boolean;
  role: string;
  platform_role: PlatformRole;
  account_status: string;
  auth_policy: string;
  auth_method: string;
  is_active: boolean;
  active_passkey_count: number;
  requires_backup_passkey: boolean;
  admin_org_ids: number[];
  last_login_at: string | null;
  created_at: string;
}

export interface AdminRecoveryResponse {
  accepted: boolean;
  message: string;
}
