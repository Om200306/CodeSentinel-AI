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
  owner: string;
  repo_name: string;
  branch?: string;
  enable_multi_agent?: boolean;
}

export interface PullRequestReviewJobRequest {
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

export interface AuthenticatedUser {
  id: number;
  github_user_id: number;
  username: string;
  email: string | null;
  avatar_url: string | null;
  role: UserRole;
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
