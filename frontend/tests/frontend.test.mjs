import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let vite;

before(async () => {
  vite = await createServer({
    root: process.cwd(),
    server: { middlewareMode: true },
    appType: "custom",
    ssr: {
      noExternal: ["react-router-dom", "react-router"],
      resolve: { conditions: ["import", "module", "default"] },
    },
    logLevel: "silent",
  });
});

after(async () => {
  if (vite) {
    await vite.close();
  }
});

test("API services call expected endpoints and normalize errors", async () => {
  const { apiClient, ApiError, getApiErrorMessage } = await vite.ssrLoadModule(
    "/src/api/axios.ts",
  );
  const { repositoryService } = await vite.ssrLoadModule("/src/api/repositoryService.ts");
  const { pullRequestService } = await vite.ssrLoadModule("/src/api/pullRequestService.ts");
  const { jobService } = await vite.ssrLoadModule("/src/api/jobService.ts");
  const { historyService } = await vite.ssrLoadModule("/src/api/historyService.ts");
  const { reviewService } = await vite.ssrLoadModule("/src/api/reviewService.ts");

  const calls = [];
  const originalAdapter = apiClient.defaults.adapter;

  apiClient.defaults.adapter = async (config) => {
    calls.push({
      method: config.method?.toUpperCase(),
      url: config.url,
      params: config.params,
      data: config.data ? JSON.parse(config.data) : undefined,
    });

    if (config.url === "/history/dashboard") {
      return {
        data: {
          total_repositories: 2,
          total_pull_requests: 3,
          total_reviews: 4,
          total_findings: 5,
          critical_high_findings: 1,
          severity_distribution: { critical: 1, high: 0, medium: 2, low: 2, info: 0 },
          passed_test_executions: 3,
          failed_test_executions: 1,
          skipped_test_executions: 0,
          recent_reviews: [],
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    if (config.url === "/history/repositories" && config.method === "post") {
      return {
        data: {
          id: 1,
          user_id: 1,
          github_repo_id: 9001,
          name: "demo",
          full_name: "octocat/demo",
          html_url: "https://github.com/octocat/demo",
          created_at: "2026-12-10T00:00:00Z",
          pull_request_count: 0,
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    if (config.url === "/jobs/pull-request-review") {
      return {
        data: {
          job_id: "job-123",
          status: "PENDING",
          message: "Pull request review job submitted.",
          task_type: "pull_request_review",
          deduplicated: false,
        },
        status: 202,
        statusText: "Accepted",
        headers: {},
        config,
      };
    }

    if (config.url === "/github/pull-requests") {
      return { data: [], status: 200, statusText: "OK", headers: {}, config };
    }

    if (config.url === "/github/pull-request/publish-review") {
      return {
        data: {
          review_id: 555,
          review_url: "https://github.com/octocat/demo/pull/1#review-555",
          state: "COMMENTED",
          submitted_at: null,
          db_review_id: 10,
          db_status: "published",
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    const err = new Error("Not found");
    err.isAxiosError = true;
    err.response = { status: 404, data: { detail: "Review not found." } };
    throw err;
  };

  try {
    const dash = await historyService.getDashboardSummary();
    assert.equal(dash.total_repositories, 2);

    const repo = await repositoryService.registerRepository("octocat", "demo");
    assert.equal(repo.full_name, "octocat/demo");

    await pullRequestService.listFromGitHub("octocat", "demo", "open", 20);

    const job = await jobService.submitPullRequestReview({
      owner: "octocat",
      repo_name: "demo",
      pull_number: 4,
    });
    assert.equal(job.job_id, "job-123");

    const pub = await reviewService.publishReview({
      owner: "octocat",
      repo_name: "demo",
      pull_number: 4,
      event: "COMMENT",
      body: "Looks solid",
      comments: [],
      head_sha: "abc1234",
      db_review_id: 10,
    });
    assert.equal(pub.db_status, "published");

    await assert.rejects(
      () => reviewService.getReviewDetail(99999),
      (err) => err instanceof ApiError && err.status === 404 && getApiErrorMessage(err) === "Review not found.",
    );

    assert.deepEqual(
      calls.map((c) => `${c.method} ${c.url}`),
      [
        "GET /history/dashboard",
        "POST /history/repositories",
        "POST /github/pull-requests",
        "POST /jobs/pull-request-review",
        "POST /github/pull-request/publish-review",
        "GET /history/review/99999",
      ],
    );
  } finally {
    apiClient.defaults.adapter = originalAdapter;
  }
});

test("Formatters resolve evidence and split repo names", async () => {
  const { shortSha, splitFullName, findEvidenceForFinding } =
    await vite.ssrLoadModule("/src/utils/formatters.ts");

  assert.equal(shortSha("abcdef123456"), "abcdef1");
  assert.deepEqual(splitFullName("octocat/demo"), { owner: "octocat", repoName: "demo" });

  const evidence = findEvidenceForFinding(
    {
      id: 1,
      source: "ai",
      tool: null,
      rule_id: null,
      file_path: "app.py",
      category: "security",
      severity: "high",
      title: "SQLi",
      description: "Unsafe query",
      line: 10,
      confidence: 0.9,
      recommendation: "Use parameters",
    },
    [
      {
        category: "security",
        severity: "high",
        confidence: 0.9,
        title: "SQLi",
        description: "Unsafe query",
        file_path: "app.py",
        line: 10,
        evidence: "cursor.execute(f'SELECT {x}')",
        recommendation: "Use parameters",
      },
    ],
  );
  assert.equal(evidence, "cursor.execute(f'SELECT {x}')");
});

test("FindingsSection, GeneratedTestsSection, and PublishReviewPanel render safely", async () => {
  const { FindingsSection } = await vite.ssrLoadModule(
    "/src/components/findings/FindingsSection.tsx",
  );
  const { GeneratedTestsSection } = await vite.ssrLoadModule(
    "/src/components/tests/GeneratedTestsSection.tsx",
  );
  const { PublishReviewPanel } = await vite.ssrLoadModule(
    "/src/components/reviews/PublishReviewPanel.tsx",
  );
  const { ToastProvider } = await vite.ssrLoadModule("/src/context/ToastContext.tsx");

  const findingsHtml = renderToStaticMarkup(
    React.createElement(FindingsSection, {
      staticFindings: [
        {
          id: 1,
          source: "static",
          tool: "bandit",
          rule_id: "B101",
          file_path: "app/main.py",
          category: "security",
          severity: "low",
          title: "[bandit] B101",
          description: "<script>alert(1)</script>",
          line: 5,
          confidence: null,
          recommendation: "Avoid assert",
        },
      ],
      aiFindings: [
        {
          id: 2,
          source: "ai",
          tool: null,
          rule_id: null,
          file_path: "app/auth.py",
          category: "bug",
          severity: "critical",
          title: "Missing auth guard",
          description: "Bypass possible",
          line: 12,
          confidence: 0.95,
          recommendation: "Check permissions",
        },
      ],
    }),
  );

  assert.match(findingsHtml, /Missing auth guard/);
  assert.match(findingsHtml, /Confidence: 95%/);
  assert.doesNotMatch(findingsHtml, /<script>alert\(1\)<\/script>/);
  assert.match(findingsHtml, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);

  const testsHtml = renderToStaticMarkup(
    React.createElement(GeneratedTestsSection, {
      generatedTests: [
        {
          file_path: "app/calc.py",
          framework: "pytest",
          test_name: "test_add",
          description: "Tests add",
          test_code: "def test_add():\n    assert 1 + 1 == 2",
        },
      ],
      testExecutions: [
        {
          id: 1,
          framework: "pytest",
          status: "passed",
          duration_seconds: 0.45,
          results: { stdout: "1 passed in 0.12s", stderr: "" },
          created_at: "2026-12-10T00:00:00Z",
        },
      ],
    }),
  );

  assert.match(testsHtml, /test_add/);
  assert.match(testsHtml, /1 passed in 0\.12s/);

  const publishHtml = renderToStaticMarkup(
    React.createElement(
      ToastProvider,
      null,
      React.createElement(PublishReviewPanel, {
        review: {
          id: 10,
          pull_request_id: 2,
          repository_id: 1,
          review_type: "pull_request",
          branch: "feat/x",
          head_sha: "abc1234def",
          status: "completed",
          overall_risk: "medium",
          summary: "Summary text",
          github_review_id: null,
          github_review_url: null,
          published_at: null,
          created_at: "2026-12-10T00:00:00Z",
          pull_request: {
            id: 2,
            repository_id: 1,
            number: 42,
            title: "Fix issue",
            state: "open",
            base_branch: "main",
            head_branch: "feat/x",
            head_sha: "abc1234def",
            html_url: "https://github.com/octocat/demo/pull/42",
            created_at: "2026-12-10T00:00:00Z",
          },
          static_findings: [],
          ai_findings: [],
          review_comments: [
            {
              id: 7,
              file_path: "app/auth.py",
              line: 12,
              severity: "high",
              body: "Validate token",
              github_comment_id: null,
              status: "draft",
            },
          ],
          test_executions: [],
          report: {},
        },
        onPublished: () => {},
      }),
    ),
  );

  assert.match(publishHtml, /GitHub Review Approval/);
  assert.match(publishHtml, /app\/auth\.py:12/);
  assert.match(publishHtml, /Preview &amp; Publish to GitHub/);
});

test("Common UI and AppShell layout render cleanly in MemoryRouter", async () => {
  const { MemoryRouter } = await vite.ssrLoadModule("react-router-dom");
  const { AppShell } = await vite.ssrLoadModule("/src/components/layout/AppShell.tsx");
  const { ThemeProvider } = await vite.ssrLoadModule("/src/context/ThemeContext.tsx");
  const { ConfirmDialog } = await vite.ssrLoadModule(
    "/src/components/common/ConfirmDialog.tsx",
  );
  const { Pagination } = await vite.ssrLoadModule("/src/components/common/Pagination.tsx");

  const shellHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(
        MemoryRouter,
        { initialEntries: ["/repositories"] },
        React.createElement(AppShell),
      ),
    ),
  );
  assert.match(shellHtml, /CodeSentinel AI/);
  assert.match(shellHtml, /Repositories/);
  assert.match(shellHtml, /Review History/);

  const dialogHtml = renderToStaticMarkup(
    React.createElement(ConfirmDialog, {
      open: true,
      title: "Publish Review",
      description: "Confirm publish",
      onConfirm: () => {},
      onCancel: () => {},
    }),
  );
  assert.match(dialogHtml, /role="dialog"/);

  const pageHtml = renderToStaticMarkup(
    React.createElement(Pagination, {
      total: 30,
      limit: 10,
      offset: 10,
      onPageChange: () => {},
    }),
  );
  assert.match(pageHtml, /11/);
  assert.match(pageHtml, /20/);
  assert.match(pageHtml, /30/);
});

test("Phase 13 intelligence/memory services and report components render cleanly", async () => {
  const { apiClient } = await vite.ssrLoadModule("/src/api/axios.ts");
  const { intelligenceService } = await vite.ssrLoadModule(
    "/src/api/intelligenceService.ts",
  );
  const { memoryService } = await vite.ssrLoadModule("/src/api/memoryService.ts");
  const { IntelligenceReportSection } = await vite.ssrLoadModule(
    "/src/components/reviews/IntelligenceReportSection.tsx",
  );
  const { FindingsSection } = await vite.ssrLoadModule(
    "/src/components/findings/FindingsSection.tsx",
  );

  const calls = [];
  const originalAdapter = apiClient.defaults.adapter;
  apiClient.defaults.adapter = async (config) => {
    calls.push({ method: config.method?.toUpperCase(), url: config.url, params: config.params });
    if (config.url === "/intelligence/repositories/1/architecture") {
      return {
        data: {
          repository_id: 1,
          full_name: "octocat/demo",
          branch: "main",
          commit_sha: "abc1234",
          languages: { Python: 5 },
          frameworks: ["FastAPI"],
          key_directories: ["app"],
          entry_points: ["app/main.py"],
          components: {},
          architecture_summary: "FastAPI app",
          conventions: {
            architectural_pattern: "Layered",
            naming_conventions: {},
            reusable_components: [],
            shared_utilities: [],
            service_singletons: [],
          },
          dependency_edges_count: 3,
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }
    if (config.url === "/intelligence/search") {
      return {
        data: {
          repository_name: "octocat/demo",
          commit_sha: "abc1234",
          query: "auth",
          total: 0,
          results: [],
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }
    if (config.url === "/memory/1/settings") {
      return {
        data: { repository_id: 1, full_name: "octocat/demo", memory_enabled: false },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }
    return {
      data: {
        repository_id: 1,
        full_name: "octocat/demo",
        memory_enabled: true,
        total: 0,
        limit: 20,
        offset: 0,
        items: [],
      },
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    };
  };

  try {
    const arch = await intelligenceService.getRepositoryArchitecture(1, "main");
    assert.equal(arch.full_name, "octocat/demo");
    await intelligenceService.semanticSearch({
      repository_id: 1,
      commit_sha: "abc1234",
      query: "auth",
    });
    await memoryService.listMemories(1, { status: "open" });
    const toggled = await memoryService.updateSettings(1, false);
    assert.equal(toggled.memory_enabled, false);
    assert.equal(calls.length, 4);
  } finally {
    apiClient.defaults.adapter = originalAdapter;
  }

  const intelHtml = renderToStaticMarkup(
    React.createElement(IntelligenceReportSection, {
      report: {
        repository_architecture: {
          repository: "octocat/demo",
          architectural_pattern: "Layered Backend Architecture",
          frameworks: ["FastAPI", "SQLAlchemy"],
          languages: { Python: 12 },
          entry_points: ["app/main.py"],
          summary: "Layered architecture summary",
        },
        agent_execution: {
          succeeded_agents: 4,
          failed_agents: 0,
          conflicts_resolved: 1,
          total_duration_ms: 42,
          token_usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150 },
          agents: [
            {
              agent_name: "SecurityAgent",
              status: "completed",
              duration_ms: 12,
              finding_count: 1,
            },
          ],
        },
        cross_file_bugs: [
          {
            category: "bug",
            severity: "high",
            confidence: 0.9,
            title: "Missing required argument calling 'check_token'",
            description: "Caller omitted strict parameter.",
            file_path: "app/routes/login.py",
            line: 4,
            evidence: "check_token(token)",
            recommendation: "Pass strict=True.",
            finding_type: "signature_mismatch",
            related_files: ["app/services/auth_service.py"],
            related_line: 1,
          },
        ],
        remediation_order: [
          {
            priority: 1,
            severity: "high",
            category: "bug",
            title: "Missing required argument calling 'check_token'",
            file_path: "app/routes/login.py",
            line: 4,
            rationale: "Pass strict=True.",
          },
        ],
      },
    }),
  );
  assert.match(intelHtml, /Repository Architecture Summary/);
  assert.match(intelHtml, /SecurityAgent/);
  assert.match(intelHtml, /app\/services\/auth_service\.py/);
  assert.match(intelHtml, /Recommended Remediation Order/);

  const findingsHtml = renderToStaticMarkup(
    React.createElement(FindingsSection, {
      staticFindings: [],
      aiFindings: [
        {
          id: 99,
          source: "ai",
          tool: null,
          rule_id: null,
          file_path: "app/routes/login.py",
          category: "bug",
          severity: "high",
          title: "Missing required argument calling 'check_token'",
          description: "Missing argument.",
          line: 4,
          confidence: 0.9,
          recommendation: "Pass strict=True.",
        },
      ],
      aiReportFindings: [
        {
          category: "bug",
          severity: "high",
          confidence: 0.9,
          title: "Missing required argument calling 'check_token'",
          description: "Missing argument.",
          file_path: "app/routes/login.py",
          line: 4,
          evidence: "check_token(token)",
          recommendation: "Pass strict=True.",
          agent_name: "BugDetectionAgent",
          related_files: ["app/services/auth_service.py"],
          is_recurring: true,
          recurrence_count: 3,
        },
      ],
    }),
  );
  assert.match(findingsHtml, /BugDetectionAgent/);
  assert.match(findingsHtml, /Recurring x3/);
  assert.match(findingsHtml, /app\/services\/auth_service\.py/);
});


test("authService, in-memory token, and 401 refresh interceptor work safely", async () => {
  const {
    apiClient,
    getAccessToken,
    setAccessToken,
    registerSessionExpiredHandler,
  } = await vite.ssrLoadModule("/src/api/axios.ts");
  const { authService } = await vite.ssrLoadModule("/src/api/authService.ts");

  const originalAdapter = apiClient.defaults.adapter;
  const calls = [];
  let refreshCount = 0;

  apiClient.defaults.adapter = async (config) => {
    calls.push({ method: config.method?.toUpperCase(), url: config.url, auth: config.headers?.Authorization });

    if (config.url === "/auth/github/login") {
      return {
        data: { authorization_url: "https://github.com/login/oauth/authorize?state=s1", state: "s1" },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    if (config.url === "/auth/github/exchange") {
      return {
        data: {
          access_token: "jwt-token-1",
          refresh_token: "ref-token-1",
          token_type: "bearer",
          expires_in: 1800,
          user: {
            id: 1,
            github_user_id: 101,
            username: "alice",
            email: "alice@example.com",
            avatar_url: null,
            role: "developer",
            is_active: true,
            has_github_token: true,
            last_login_at: null,
            created_at: "2026-12-13T00:00:00Z",
          },
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    if (config.url === "/auth/refresh") {
      refreshCount += 1;
      return {
        data: {
          access_token: "jwt-token-refreshed",
          refresh_token: "ref-token-2",
          token_type: "bearer",
          expires_in: 1800,
          user: {
            id: 1,
            github_user_id: 101,
            username: "alice",
            email: null,
            avatar_url: null,
            role: "developer",
            is_active: true,
            has_github_token: true,
            last_login_at: null,
            created_at: "2026-12-13T00:00:00Z",
          },
        },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    if (config.url === "/auth/me") {
      if (config.headers?.Authorization === "Bearer jwt-token-refreshed") {
        return {
          data: {
            id: 1,
            github_user_id: 101,
            username: "alice",
            email: null,
            avatar_url: null,
            role: "developer",
            is_active: true,
            has_github_token: true,
            last_login_at: null,
            created_at: "2026-12-13T00:00:00Z",
          },
          status: 200,
          statusText: "OK",
          headers: {},
          config,
        };
      }
      const err = new Error("Unauthorized");
      err.isAxiosError = true;
      err.config = config;
      err.response = { status: 401, data: { detail: "Token expired" } };
      throw err;
    }

    if (config.url === "/auth/logout") {
      return {
        data: { logged_out: true, message: "Logged out successfully." },
        status: 200,
        statusText: "OK",
        headers: {},
        config,
      };
    }

    throw new Error(`Unexpected URL: ${config.url}`);
  };

  try {
    setAccessToken(null);
    const loginRes = await authService.getGitHubLoginUrl("http://localhost:5173/auth/callback");
    assert.equal(loginRes.state, "s1");

    const ex = await authService.exchangeOAuthCode("code-1", "s1");
    assert.equal(ex.user.username, "alice");
    assert.equal(getAccessToken(), "jwt-token-1");

    // 401 triggers single refresh and retries /auth/me with refreshed token
    const me = await authService.getMe();
    assert.equal(me.username, "alice");
    assert.equal(refreshCount, 1);
    assert.equal(getAccessToken(), "jwt-token-refreshed");

    await authService.logout();
    assert.equal(getAccessToken(), null);

    // Failed refresh invokes sessionExpiredHandler
    let expiredCalled = false;
    registerSessionExpiredHandler(() => {
      expiredCalled = true;
    });
    apiClient.defaults.adapter = async (config) => {
      const err = new Error("Unauthorized");
      err.isAxiosError = true;
      err.config = config;
      err.response = { status: 401, data: { detail: "Session invalid" } };
      throw err;
    };
    await assert.rejects(() => authService.getMe());
    assert.equal(expiredCalled, true);
  } finally {
    registerSessionExpiredHandler(null);
    setAccessToken(null);
    apiClient.defaults.adapter = originalAdapter;
  }
});

test("ErrorBoundary, Login, and ProtectedRoute render safely", async () => {
  const { MemoryRouter } = await vite.ssrLoadModule("react-router-dom");
  const { ErrorBoundary } = await vite.ssrLoadModule("/src/components/common/ErrorBoundary.tsx");
  const { AuthProvider } = await vite.ssrLoadModule("/src/context/AuthContext.tsx");
  const { Login } = await vite.ssrLoadModule("/src/pages/Login.tsx");

  const okHtml = renderToStaticMarkup(
    React.createElement(
      ErrorBoundary,
      null,
      React.createElement("div", null, "Healthy Child"),
    ),
  );
  assert.match(okHtml, /Healthy Child/);

  const loginHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ["/login"] },
      React.createElement(
        AuthProvider,
        null,
        React.createElement(Login),
      ),
    ),
  );
  assert.match(loginHtml, /Checking authentication status|Continue with GitHub/);
});


test("Multi-tenant organization, repository RBAC, and invitation API services call expected endpoints", async () => {
  const { apiClient } = await vite.ssrLoadModule("/src/api/axios.ts");
  const { organizationService } = await vite.ssrLoadModule("/src/api/organizationService.ts");
  const { repositoryService } = await vite.ssrLoadModule("/src/api/repositoryService.ts");
  const { invitationService } = await vite.ssrLoadModule("/src/api/invitationService.ts");
  const { historyService } = await vite.ssrLoadModule("/src/api/historyService.ts");
  const { jobService } = await vite.ssrLoadModule("/src/api/jobService.ts");

  const calls = [];
  const originalAdapter = apiClient.defaults.adapter;
  apiClient.defaults.adapter = async (config) => {
    calls.push({
      method: config.method?.toUpperCase(),
      url: config.url,
      params: config.params,
      data: config.data ? JSON.parse(config.data) : undefined,
    });
    return {
      data: { items: [], total: 0, limit: 20, offset: 0 },
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    };
  };

  try {
    await organizationService.listMyOrganizations();
    await organizationService.getMyPermissions();
    await organizationService.adminCreateOrganization({ name: "Acme", slug: "acme" });
    await organizationService.getGitHubSetupUrl(4);
    await organizationService.linkGitHubInstallation(4, 9988, "state-1");
    await repositoryService.listAccessible({ organization_id: 4 });
    await repositoryService.updateSettings(10, { allow_developer_pr_publish: true });
    await repositoryService.transferOwnership(10, {
      new_owner_user_id: 22,
      previous_owner_new_role: "developer",
    });
    await repositoryService.createInvitation(10, { role: "developer", github_username: "alice" });
    await invitationService.listPending();
    await invitationService.previewByToken("tok-abc");
    await invitationService.acceptByToken("tok-abc");
    await historyService.getDashboardSummary(4);
    await jobService.listJobs({ organization_id: 4 });

    assert.equal(calls[0].url, "/me/organizations");
    assert.equal(calls[1].url, "/me/permissions");
    assert.deepEqual(calls[2], {
      method: "POST",
      url: "/admin/organizations",
      params: undefined,
      data: { name: "Acme", slug: "acme" },
    });
    assert.equal(calls[3].url, "/organizations/4/github/installations/setup-url");
    assert.equal(calls[4].url, "/organizations/4/github/installations");
    assert.deepEqual(calls[5].params, { limit: 50, offset: 0, organization_id: 4 });
    assert.deepEqual(calls[6], {
      method: "PATCH",
      url: "/repositories/10/settings",
      params: undefined,
      data: { allow_developer_pr_publish: true },
    });
    assert.equal(calls[7].url, "/repositories/10/transfer-ownership");
    assert.equal(calls[8].url, "/repositories/10/members/invitations");
    assert.equal(calls[9].url, "/invitations/pending");
    assert.equal(calls[10].url, "/invitations/tok-abc");
    assert.equal(calls[11].url, "/invitations/tok-abc/accept");
    assert.deepEqual(calls[12].params, { organization_id: 4 });
    assert.deepEqual(calls[13].params, { limit: 20, offset: 0, organization_id: 4 });
  } finally {
    apiClient.defaults.adapter = originalAdapter;
  }
});

test("Phase 11 organization, repository workspace, and invitation views render safely", async () => {
  const { MemoryRouter, Route, Routes } = await vite.ssrLoadModule("react-router-dom");
  const { AuthProvider } = await vite.ssrLoadModule("/src/context/AuthContext.tsx");
  const { ThemeProvider } = await vite.ssrLoadModule("/src/context/ThemeContext.tsx");
  const { ToastProvider } = await vite.ssrLoadModule("/src/context/ToastContext.tsx");
  const { TenantProvider } = await vite.ssrLoadModule("/src/context/TenantContext.tsx");
  const { Sidebar } = await vite.ssrLoadModule("/src/components/layout/Sidebar.tsx");
  const { Organizations } = await vite.ssrLoadModule("/src/pages/Organizations.tsx");
  const { RepositoryDetails } = await vite.ssrLoadModule("/src/pages/RepositoryDetails.tsx");
  const { Invitations } = await vite.ssrLoadModule("/src/pages/Invitations.tsx");

  const wrap = (initialPath, element) =>
    renderToStaticMarkup(
      React.createElement(
        ThemeProvider,
        null,
        React.createElement(
          ToastProvider,
          null,
          React.createElement(
            MemoryRouter,
            { initialEntries: [initialPath] },
            React.createElement(
              AuthProvider,
              null,
              React.createElement(
                TenantProvider,
                null,
                element,
              ),
            ),
          ),
        ),
      ),
    );

  const sidebarHtml = wrap("/organizations", React.createElement(Sidebar, { mobileOpen: false, onClose: () => {} }));
  assert.match(sidebarHtml, /Organizations/);
  assert.match(sidebarHtml, /Invitations/);

  const orgsHtml = wrap("/organizations", React.createElement(Organizations));
  assert.match(orgsHtml, /Organizations &amp; Workspaces/);

  const repoHtml = wrap(
    "/repositories/7",
    React.createElement(
      Routes,
      null,
      React.createElement(Route, { path: "/repositories/:repoId", element: React.createElement(RepositoryDetails) }),
    ),
  );
  assert.match(repoHtml, /Loading repository workspace/);

  const invHtml = wrap("/invitations", React.createElement(Invitations));
  assert.match(invHtml, /Repository Invitations/);
});


test("Phase 12 RBAC guards, permission hook, and read-only banners render safely", async () => {
  const { MemoryRouter } = await vite.ssrLoadModule("react-router-dom");
  const { AuthProvider } = await vite.ssrLoadModule("/src/context/AuthContext.tsx");
  const { TenantProvider } = await vite.ssrLoadModule("/src/context/TenantContext.tsx");
  const { ThemeProvider } = await vite.ssrLoadModule("/src/context/ThemeContext.tsx");
  const { ToastProvider } = await vite.ssrLoadModule("/src/context/ToastContext.tsx");
  const { ProtectedRoute } = await vite.ssrLoadModule("/src/components/auth/ProtectedRoute.tsx");
  const { RequirePermission, ReadOnlyViewerBanner } = await vite.ssrLoadModule(
    "/src/components/auth/RequirePermission.tsx",
  );
  const { PERM_PR_PUBLISH, PERM_REVIEW_RUN, PERM_MEMORY_CLEAR, useRepoPermissions } =
    await vite.ssrLoadModule("/src/hooks/usePermission.ts");
  const { PublishReviewPanel } = await vite.ssrLoadModule(
    "/src/components/reviews/PublishReviewPanel.tsx",
  );

  assert.equal(PERM_PR_PUBLISH, "pr:publish");
  assert.equal(PERM_REVIEW_RUN, "review:run");
  assert.equal(PERM_MEMORY_CLEAR, "memory:clear");

  function HookProbe() {
    const perms = useRepoPermissions(123);
    return React.createElement(
      "div",
      null,
      `canPublish:${String(perms.can(PERM_PR_PUBLISH))}`,
    );
  }

  // Inside AuthProvider + TenantProvider with no logged-in user yet, writes fail-closed
  const probeHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ["/"] },
      React.createElement(
        AuthProvider,
        null,
        React.createElement(
          TenantProvider,
          null,
          React.createElement(HookProbe),
          React.createElement(
            RequirePermission,
            {
              repoId: 123,
              permission: PERM_PR_PUBLISH,
              fallback: React.createElement(ReadOnlyViewerBanner, { role: "viewer" }),
            },
            React.createElement("button", null, "Secret Publish"),
          ),
        ),
      ),
    ),
  );
  assert.match(probeHtml, /canPublish:false/);
  assert.doesNotMatch(probeHtml, /Secret Publish/);
  assert.match(probeHtml, /Read-only access/);

  // PublishReviewPanel inside AuthProvider with unauthenticated/viewer context hides publish controls cleanly
  const gatedPublishHtml = renderToStaticMarkup(
    React.createElement(
      ThemeProvider,
      null,
      React.createElement(
        ToastProvider,
        null,
        React.createElement(
          MemoryRouter,
          { initialEntries: ["/reviews/10"] },
          React.createElement(
            AuthProvider,
            null,
            React.createElement(
              TenantProvider,
              null,
              React.createElement(PublishReviewPanel, {
                review: {
                  id: 10,
                  pull_request_id: 2,
                  repository_id: 99,
                  review_type: "pull_request",
                  branch: "feat/x",
                  head_sha: "abc1234def",
                  status: "completed",
                  overall_risk: "medium",
                  summary: "Summary text",
                  github_review_id: null,
                  github_review_url: null,
                  published_at: null,
                  created_at: "2026-12-10T00:00:00Z",
                  pull_request: {
                    id: 2,
                    repository_id: 99,
                    number: 42,
                    title: "Fix issue",
                    state: "open",
                    base_branch: "main",
                    head_branch: "feat/x",
                    head_sha: "abc1234def",
                    html_url: "https://github.com/octocat/demo/pull/42",
                    created_at: "2026-12-10T00:00:00Z",
                  },
                  static_findings: [],
                  ai_findings: [],
                  review_comments: [],
                  test_executions: [],
                  report: {},
                },
                onPublished: () => {},
              }),
            ),
          ),
        ),
      ),
    ),
  );
  assert.match(gatedPublishHtml, /GitHub PR Review Publishing/);
  assert.match(gatedPublishHtml, /restricted to the Repository Owner/);

  // ProtectedRoute with requireSuperAdmin renders safely
  const adminGuardHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ["/organizations"] },
      React.createElement(
        AuthProvider,
        null,
        React.createElement(
          ProtectedRoute,
          { requireSuperAdmin: true },
          React.createElement("div", null, "Admin Only"),
        ),
      ),
    ),
  );
  assert.match(adminGuardHtml, /Verifying your session/);
});
