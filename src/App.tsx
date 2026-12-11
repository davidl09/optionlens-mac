import { Route, Routes, useLocation } from "react-router-dom";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ConnectionBanner, EngineGate, NavigationListener } from "./components/Desktop";
import { Footer, Header } from "./components/Header";
import { lazyNamed, PageSuspense } from "./components/lazyPage";
import Dashboard from "./pages/Dashboard";
import { NotFound } from "./pages/InfoPages";
import SymbolLayout from "./pages/symbol/SymbolLayout";

// the start page and the symbol pages' shell come with the app; every other page on first visit
const Alerts = lazyNamed(() => import("./pages/Alerts"), "default");
const StockBacktest = lazyNamed(() => import("./pages/Backtests"), "StockBacktest");
const OptionsBacktest = lazyNamed(() => import("./pages/Backtests"), "OptionsBacktest");
const StraddleWingBacktest = lazyNamed(() => import("./pages/Backtests"), "StraddleWingBacktest");
const CompareStraddlePage = lazyNamed(() => import("./pages/Compare"), "CompareStraddlePage");
const CompareVolatilityPage = lazyNamed(() => import("./pages/Compare"), "CompareVolatilityPage");
const AboutPage = lazyNamed(() => import("./pages/InfoPages"), "AboutPage");
const StatusPage = lazyNamed(() => import("./pages/InfoPages"), "StatusPage");
const PortfolioPage = lazyNamed(() => import("./pages/Portfolio"), "default");
const ReportPage = lazyNamed(() => import("./pages/ReportPage"), "default");
const ReportsIndex = lazyNamed(() => import("./pages/ReportsIndex"), "default");
const SettingsPage = lazyNamed(() => import("./pages/SettingsPage"), "default");
const SignalScorecardPage = lazyNamed(() => import("./pages/SignalScorecard"), "SignalScorecardPage");
const Watchlists = lazyNamed(() => import("./pages/Watchlists"), "default");
import { ViewReporter } from "./components/ViewReporter";
import { ViewScope } from "./state/view";

export default function App() {
  const { pathname } = useLocation();
  return (
    <>
      <NavigationListener />
      <EngineGate>
        <div className="app">
          <ErrorBoundary label="header" resetKey={pathname}><Header /></ErrorBoundary>
          <ConnectionBanner />
          <main className="app-main">
            <ViewReporter />
            <ViewScope>
              <ErrorBoundary label="page" resetKey={pathname}>
              <PageSuspense>
              <Routes>
                <Route path="/" element={<Dashboard />} />
                <Route path="/reports" element={<ReportsIndex />} />
                <Route path="/reports/:id" element={<ReportPage />} />
                <Route path="/s/:sym/*" element={<SymbolLayout />} />
                <Route path="/backtest/stock" element={<StockBacktest />} />
                <Route path="/backtest/options" element={<OptionsBacktest />} />
                <Route path="/backtest/straddle-wing" element={<StraddleWingBacktest />} />
                <Route path="/compare/volatility" element={<CompareVolatilityPage />} />
                <Route path="/compare/straddle" element={<CompareStraddlePage />} />
                <Route path="/watchlists" element={<Watchlists />} />
                <Route path="/portfolio" element={<PortfolioPage />} />
                <Route path="/alerts" element={<Alerts />} />
                <Route path="/signals" element={<SignalScorecardPage />} />
                <Route path="/status" element={<StatusPage />} />
                <Route path="/settings" element={<SettingsPage />} />
                <Route path="/about" element={<AboutPage />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
              </PageSuspense>
              </ErrorBoundary>
            </ViewScope>
          </main>
          <Footer />
        </div>
      </EngineGate>
    </>
  );
}
