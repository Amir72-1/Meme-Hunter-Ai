import { lazy } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "./components/Layout";

const OverviewPage = lazy(() => import("./pages/OverviewPage").then((m) => ({ default: m.OverviewPage })));
const TokensPage = lazy(() => import("./pages/TokensPage").then((m) => ({ default: m.TokensPage })));
const TokenDetailPage = lazy(() => import("./pages/TokenDetailPage").then((m) => ({ default: m.TokenDetailPage })));
const OpportunitiesPage = lazy(() =>
  import("./pages/OpportunitiesPage").then((m) => ({ default: m.OpportunitiesPage })),
);
const SecurityPage = lazy(() => import("./pages/SecurityPage").then((m) => ({ default: m.SecurityPage })));
const PortfolioPage = lazy(() => import("./pages/PortfolioPage").then((m) => ({ default: m.PortfolioPage })));
const IntelligencePage = lazy(() =>
  import("./pages/IntelligencePage").then((m) => ({ default: m.IntelligencePage })),
);
const SystemStatusPage = lazy(() =>
  import("./pages/SystemStatusPage").then((m) => ({ default: m.SystemStatusPage })),
);
const SmartTraderPage = lazy(() =>
  import("./pages/SmartTraderPage").then((m) => ({ default: m.SmartTraderPage })),
);

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/tokens" element={<TokensPage />} />
        <Route path="/tokens/:mint" element={<TokenDetailPage />} />
        <Route path="/opportunities" element={<OpportunitiesPage />} />
        <Route path="/security" element={<SecurityPage />} />
        <Route path="/portfolio" element={<PortfolioPage />} />
        <Route path="/intelligence" element={<IntelligencePage />} />
        <Route path="/smart-trader" element={<SmartTraderPage />} />
        <Route path="/system" element={<SystemStatusPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
