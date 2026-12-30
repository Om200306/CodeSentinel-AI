import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { ProtectedRoute } from "@/components/auth/ProtectedRoute";
import { ErrorBoundary } from "@/components/common/ErrorBoundary";
import { LoadingState } from "@/components/common/LoadingState";
import { AppShell } from "@/components/layout/AppShell";
import { AuthProvider } from "@/context/AuthContext";
import { TenantProvider } from "@/context/TenantContext";
import { ThemeProvider } from "@/context/ThemeContext";
import { ToastProvider } from "@/context/ToastContext";
import { AuthCallback } from "@/pages/AuthCallback";
import { Dashboard } from "@/pages/Dashboard";
import { Login } from "@/pages/Login";

const Organizations = lazy(() =>
  import("@/pages/Organizations").then((m) => ({ default: m.Organizations })),
);
const Repositories = lazy(() =>
  import("@/pages/Repositories").then((m) => ({ default: m.Repositories })),
);
const RepositoryDetails = lazy(() =>
  import("@/pages/RepositoryDetails").then((m) => ({ default: m.RepositoryDetails })),
);
const Invitations = lazy(() =>
  import("@/pages/Invitations").then((m) => ({ default: m.Invitations })),
);
const PullRequests = lazy(() =>
  import("@/pages/PullRequests").then((m) => ({ default: m.PullRequests })),
);
const Jobs = lazy(() =>
  import("@/pages/Jobs").then((m) => ({ default: m.Jobs })),
);
const JobDetails = lazy(() =>
  import("@/pages/JobDetails").then((m) => ({ default: m.JobDetails })),
);
const Intelligence = lazy(() =>
  import("@/pages/Intelligence").then((m) => ({ default: m.Intelligence })),
);
const ReviewHistory = lazy(() =>
  import("@/pages/ReviewHistory").then((m) => ({ default: m.ReviewHistory })),
);
const ReviewDetails = lazy(() =>
  import("@/pages/ReviewDetails").then((m) => ({ default: m.ReviewDetails })),
);
const Settings = lazy(() =>
  import("@/pages/Settings").then((m) => ({ default: m.Settings })),
);
const AdminLogin = lazy(() =>
  import("@/pages/admin/AdminLogin").then((m) => ({ default: m.AdminLogin })),
);
const AdminVerificationReview = lazy(() =>
  import("@/pages/admin/AdminVerificationReview").then((m) => ({
    default: m.AdminVerificationReview,
  })),
);
const AdminEnrollment = lazy(() =>
  import("@/pages/admin/AdminEnrollment").then((m) => ({ default: m.AdminEnrollment })),
);
const AdminSecuritySettings = lazy(() =>
  import("@/pages/admin/AdminSecuritySettings").then((m) => ({
    default: m.AdminSecuritySettings,
  })),
);
const AdminRecovery = lazy(() =>
  import("@/pages/admin/AdminRecovery").then((m) => ({ default: m.AdminRecovery })),
);

function LazyPage({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={<LoadingState message="Loading view..." />}>
      {children}
    </Suspense>
  );
}

export function App() {
  return (
    <ErrorBoundary>
      <ThemeProvider>
        <ToastProvider>
          <BrowserRouter>
            <Routes>
              <Route path="/admin/enroll" element={<LazyPage><AdminEnrollment /></LazyPage>} />
              <Route
                path="/admin/verification/review"
                element={<LazyPage><AdminVerificationReview /></LazyPage>}
              />
              <Route path="/admin/recovery" element={<LazyPage><AdminRecovery /></LazyPage>} />
              <Route
                path="*"
                element={
                  <AuthProvider>
                    <Routes>
                      <Route path="/login" element={<Login />} />
                      <Route path="/auth/callback" element={<AuthCallback />} />
                      <Route path="/admin/login" element={<LazyPage><AdminLogin /></LazyPage>} />

                <Route
                  element={
                    <ProtectedRoute>
                      <TenantProvider>
                        <AppShell />
                      </TenantProvider>
                    </ProtectedRoute>
                  }
                >
                  <Route path="/" element={<Dashboard />} />
                  <Route
                    path="/organizations"
                    element={
                      <LazyPage>
                        <Organizations />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/repositories/:repoId"
                    element={
                      <LazyPage>
                        <RepositoryDetails />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/invitations"
                    element={
                      <LazyPage>
                        <Invitations />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/invitations/accept"
                    element={
                      <LazyPage>
                        <Invitations />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/repositories"
                    element={
                      <LazyPage>
                        <Repositories />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/pull-requests"
                    element={
                      <LazyPage>
                        <PullRequests />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/jobs"
                    element={
                      <LazyPage>
                        <Jobs />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/jobs/:jobId"
                    element={
                      <LazyPage>
                        <JobDetails />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/intelligence"
                    element={
                      <LazyPage>
                        <Intelligence />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/history"
                    element={
                      <LazyPage>
                        <ReviewHistory />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/reviews/:reviewId"
                    element={
                      <LazyPage>
                        <ReviewDetails />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/settings"
                    element={
                      <LazyPage>
                        <Settings />
                      </LazyPage>
                    }
                  />
                  <Route
                    path="/admin/security"
                    element={
                      <ProtectedRoute requirePasskeyAuth>
                        <LazyPage>
                          <AdminSecuritySettings />
                        </LazyPage>
                      </ProtectedRoute>
                    }
                  />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </Route>
                    </Routes>
                  </AuthProvider>
                }
              />
            </Routes>
          </BrowserRouter>
        </ToastProvider>
      </ThemeProvider>
    </ErrorBoundary>
  );
}

export default App;
