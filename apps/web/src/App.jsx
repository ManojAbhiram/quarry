import { lazy, Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { AuthProvider, useAuth } from './context/AuthContext'
import { LeadProvider } from './context/LeadContext'
import { OrgProvider } from './context/OrgContext'
import { ThemeProvider } from './context/ThemeContext'
import Login from './pages/Login'
import Product from './pages/Product'
import Signup from './pages/Signup'
import ForgotPassword from './pages/ForgotPassword'
import ResetPassword from './pages/ResetPassword'
import GoogleCallback from './pages/GoogleCallback'
import Privacy from './pages/Privacy'
import OptOut from './pages/OptOut'
import HubspotCallback from './pages/HubspotCallback'
import AcceptInvite from './pages/AcceptInvite'
import { BootScreen, ErrorBoundary, NotFound, ToastProvider } from './components/kit'

const Dashboard = lazy(() => import('./pages/Dashboard'))
const Layout = lazy(() => import('./components/Layout'))
const LeadRequests = lazy(() => import('./pages/LeadRequests'))
const CreateLeadRequest = lazy(() => import('./pages/CreateLeadRequest'))
const NewRequest = lazy(() => import('./pages/NewRequest'))
const DirectCompanies = lazy(() => import('./pages/DirectCompanies'))
const RequestDetails = lazy(() => import('./pages/RequestDetails'))
const Profile = lazy(() => import('./pages/Profile'))
const LeadLists = lazy(() => import('./pages/LeadLists'))
const Compliance = lazy(() => import('./pages/Compliance'))
const Outreach = lazy(() => import('./pages/Outreach'))
const Integrations = lazy(() => import('./pages/Integrations'))
const CrmIntegrations = lazy(() => import('./pages/CrmIntegrations'))
const Watch = lazy(() => import('./pages/Watch'))
const TeamSettings = lazy(() => import('./pages/TeamSettings'))
const UiLab = import.meta.env.DEV ? lazy(() => import('./pages/UiLab')) : null

function ProtectedRoute({ children }) {
  const { user } = useAuth()
  return user ? children : <Navigate to="/login" replace />
}

function AppRoutes() {
  const { user, loading, bootError, retry } = useAuth()
  const { pathname } = useLocation()

  // Checking the saved session: show it, and if the server can't be reached say so (and keep the user signed in).
  if (loading || bootError) return <BootScreen error={bootError} onRetry={retry} />

  return (
    // A crash in one page shows an error with "Try again", and navigating away clears it.
    <ErrorBoundary resetKey={pathname}>
      <Routes>
        <Route path="/" element={user ? <Navigate to="/lead-requests" replace /> : <Product />} />
        <Route path="/login" element={user ? <Navigate to="/lead-requests" replace /> : <Login />} />
        <Route path="/register" element={user ? <Navigate to="/lead-requests" replace /> : <Signup />} />
        <Route path="/forgot-password" element={user ? <Navigate to="/lead-requests" replace /> : <ForgotPassword />} />
        <Route path="/reset-password" element={<ResetPassword />} />
        {UiLab && <Route path="/ui-lab" element={<UiLab />} />}
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/opt-out" element={<OptOut />} />
        <Route path="/auth/google/callback" element={<GoogleCallback />} />
        <Route path="/invite" element={<AcceptInvite />} />

        <Route
          element={
            <ProtectedRoute>
              <Layout />
            </ProtectedRoute>
          }
        >
          <Route path="lead-requests" element={<LeadRequests />} />
          <Route path="dashboard" element={<Dashboard />} />
          <Route path="new-request" element={<CreateLeadRequest />} />
          <Route path="request/:id/intake" element={<NewRequest />} />
          <Route path="request/:id/companies" element={<DirectCompanies />} />
          <Route path="request/:id" element={<RequestDetails />} />
          <Route path="profile" element={<Profile />} />
          <Route path="lead-lists" element={<LeadLists />} />
          <Route path="compliance" element={<Compliance />} />
          <Route path="outreach" element={<Outreach />} />
          <Route path="watch" element={<Watch />} />
          <Route path="integrations" element={<Integrations />} />
          <Route path="team" element={<TeamSettings />} />
          <Route path="billing" element={<Navigate to="/profile#usage" replace />} />
          <Route path="integrations/crm" element={<CrmIntegrations />} />
          <Route path="integrations/hubspot/callback" element={<HubspotCallback />} />
        </Route>

        <Route path="*" element={<NotFound />} />
      </Routes>
    </ErrorBoundary>
  )
}

export default function App() {
  return (
    <ThemeProvider>
      <ToastProvider>
        <BrowserRouter>
          <AuthProvider>
            <OrgProvider>
              <LeadProvider>
                <Suspense fallback={<BootScreen />}>
                  <AppRoutes />
                </Suspense>
              </LeadProvider>
            </OrgProvider>
          </AuthProvider>
        </BrowserRouter>
      </ToastProvider>
    </ThemeProvider>
  )
}
