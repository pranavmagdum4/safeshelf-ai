import { useEffect, useState } from "react";
import { getAuthToken, getHealth, getMe, setAuthToken, setUnauthorizedHandler } from "./api.js";
import AppShell from "./components/layout/AppShell.jsx";
import Button from "./components/Button.jsx";
import LoginPage from "./pages/LoginPage.jsx";
import ScanPage from "./pages/ScanPage.jsx";
import ReviewPage from "./pages/ReviewPage.jsx";
import WorklistPage from "./pages/WorklistPage.jsx";
import DispatchGatePage from "./pages/DispatchGatePage.jsx";
import RootCausePage from "./pages/RootCausePage.jsx";
import POsPage from "./pages/POsPage.jsx";
import ReportsPage from "./pages/ReportsPage.jsx";
import DashboardPage from "./pages/DashboardPage.jsx";
import AnalyticsPage from "./pages/AnalyticsPage.jsx";
import SuppliersPage from "./pages/SuppliersPage.jsx";
import CompliancePage from "./pages/CompliancePage.jsx";
import AuditLogPage from "./pages/AuditLogPage.jsx";

// Dashboard is SUPERVISOR-only (see nav.js), so only a SUPERVISOR can land
// there by default - WORKER keeps the pre-Phase-18 default of "review".
function defaultTabForRole(role) {
  return role === "SUPERVISOR" ? "dashboard" : "review";
}

export default function App() {
  const [tab, setTab] = useState("review");
  const [backendStatus, setBackendStatus] = useState("checking...");
  const [needsReviewCount, setNeedsReviewCount] = useState(0);
  const [me, setMe] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);

  useEffect(() => {
    getHealth()
      .then((data) => setBackendStatus(data.status))
      .catch(() => setBackendStatus("unreachable"));
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setAuthToken(null);
      setMe(null);
    });

    if (getAuthToken()) {
      getMe()
        .then((data) => {
          setMe(data);
          setTab(defaultTabForRole(data.role));
        })
        .catch(() => setAuthToken(null))
        .finally(() => setAuthChecked(true));
    } else {
      setAuthChecked(true);
    }
  }, []);

  function handleLoggedIn(loginData) {
    setAuthToken(loginData.access_token);
    setMe({ role: loginData.role, store: loginData.store });
    setTab(defaultTabForRole(loginData.role));
  }

  function handleLogout() {
    setAuthToken(null);
    setMe(null);
  }

  if (!authChecked) return null;
  if (!me) return <LoginPage onLoggedIn={handleLoggedIn} />;

  const canReview = me.role === "SUPERVISOR";

  const header = (
    <>
      <div>
        <h1 style={{ marginBottom: 4 }}>SafeShelf AI</h1>
        <p style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
          Backend: {backendStatus} &middot; {me.store.name} ({me.role})
        </p>
      </div>
      <Button size="sm" onClick={handleLogout}>
        Logout
      </Button>
    </>
  );

  return (
    <AppShell role={me.role} activeTab={tab} onTabChange={setTab} badgeCounts={{ review: needsReviewCount }} header={header}>
      {tab === "dashboard" && <DashboardPage />}
      {tab === "scan" && <ScanPage onNavigateToReview={() => setTab("review")} />}
      {tab === "review" && <ReviewPage onCountChange={setNeedsReviewCount} canReview={canReview} />}
      {tab === "worklist" && <WorklistPage canDecide={canReview} />}
      {tab === "dispatch" && <DispatchGatePage />}
      {tab === "documents" && <POsPage canManage={canReview} />}
      {tab === "suppliers" && <SuppliersPage />}
      {tab === "rootcause" && <RootCausePage />}
      {tab === "reports" && <ReportsPage />}
      {tab === "analytics" && <AnalyticsPage />}
      {tab === "compliance" && <CompliancePage />}
      {tab === "audit" && <AuditLogPage />}
    </AppShell>
  );
}
