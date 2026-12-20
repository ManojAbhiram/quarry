import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { AlertTriangle, ArrowLeft, Building2, Gauge, Loader2, Pencil, Terminal, Users, XCircle } from 'lucide-react'
import { Button, StatusBadge } from '../../components/kit'
import { contactOf, matchScore } from './leadHelpers'

const GLOW = {
  completed: 'bg-ok/30',
  partial: 'bg-warn/30',
  failed: 'bg-bad/30',
  running: 'bg-primary-500/40',
}

/** The numbers of a run at a glance: companies, contacts and the average match. */
export function summarize(leads) {
  const scored = leads.filter((l) => !Number.isNaN(parseFloat(l?.match_score)))
  const contacts = leads.filter((l) => contactOf(l).name).length
  const average = scored.length ? Math.round(scored.reduce((sum, l) => sum + matchScore(l), 0) / scored.length) : null
  return { companies: leads.length, contacts, average }
}

function StatCard({ icon: Icon, label, value, hint }) {
  return (
    <li data-reveal className="flex min-w-0 flex-col gap-1 px-2 py-2 sm:flex-row sm:items-center sm:gap-2 sm:px-4">
      <Icon aria-hidden="true" className="hidden h-4 w-4 shrink-0 text-primary-700 md:block dark:text-primary-300" />
      <span className="text-xs font-semibold text-muted">{label}</span>
      <span className="text-lg font-bold tabular-nums text-ink sm:ml-auto">{value ?? <span aria-label="not available">&mdash;</span>}</span>
      {hint && <span className="sr-only">{hint}</span>}
    </li>
  )
}

/** Title, glowing status chip, page-level actions and a stat strip for a run. */
export default function RunHeader({ request, mode, runState, leads = [], isDirect, onEdit, onToggleDetails, detailsOpen, actions }) {
  const status = runState === 'partial' ? 'partial' : String(request.status || '').toLowerCase() === 'active' ? 'running' : request.status
  const glow = GLOW[String(status || '').toLowerCase()]
  const meta = [request.business_type, request.location].filter(Boolean)
  const reviewed = leads.some((lead) => lead.qualification_status === 'needs_review')
  const stats = summarize(leads.filter((lead) => lead.qualification_status !== 'needs_review'))
  return (
    <header className="mb-3">
      <div data-reveal>
        <Link to="/lead-requests" className="mb-1 inline-flex h-10 items-center gap-1.5 rounded-lg text-sm font-medium text-muted transition-colors hover:text-ink sm:h-8">
          <ArrowLeft aria-hidden="true" className="h-4 w-4" />
          Lead requests
        </Link>
      </div>
      <div data-reveal>
      <div className="relative py-2">
        <div className="relative flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 basis-full sm:basis-0 sm:flex-1">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <span className="relative inline-flex">
                {glow && <span aria-hidden="true" className={clsx('absolute inset-0 rounded-full blur-md', glow, runState === 'running' && 'animate-pulse')} />}
                <StatusBadge status={status} className="relative" />
              </span>
              {isDirect && <span className="rounded-full bg-head px-2.5 py-1 text-xs font-semibold text-muted ring-1 ring-inset ring-line">Direct companies</span>}
              {mode && <span className="text-xs font-semibold text-ink">{({ quick: 'Quick', standard: 'Standard', deep: 'Deep' })[mode]} research</span>}
              {request.time_taken != null && <span className="text-xs tabular-nums text-muted">{Math.ceil(request.time_taken)}s processing</span>}
              {request.usage?.estimated_cost_usd != null && (
                <span className="text-xs tabular-nums text-muted">
                  {request.usage.search_calls} searches · {request.usage.model_calls} model calls ·
                  {' '}${Number(request.usage.estimated_cost_usd).toFixed(3)} estimated
                </span>
              )}
              {meta.length > 0 && <span className="break-words text-xs font-medium text-muted">{meta.join(' · ')}</span>}
            </div>
            <h1 className="mt-1.5 text-xl sm:text-2xl font-bold tracking-tight text-ink break-words">{request.title || 'Untitled request'}</h1>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {!isDirect && (
              <Button variant="secondary" aria-pressed={detailsOpen} onClick={onToggleDetails}>
                <Terminal aria-hidden="true" className="h-4 w-4" />
                Run details
              </Button>
            )}
            <Button variant="secondary" onClick={onEdit}>
              <Pencil aria-hidden="true" className="h-4 w-4" />
              Edit request
            </Button>
            {actions}
          </div>
        </div>
      </div>
      </div>
      <ul aria-label="Run summary" className={clsx('mt-2 grid divide-x divide-line rounded-xl border border-line bg-surface', mode === 'quick' ? 'grid-cols-2' : 'grid-cols-3')}>
        <StatCard icon={Building2} label={reviewed ? (isDirect ? 'Resolved companies' : 'Qualified companies') : 'Companies'} value={stats.companies} hint="found by this run" />
        {mode !== 'quick' && <StatCard icon={Users} label="Contacts" value={stats.contacts} hint={stats.companies > 0 ? 'companies with a named buyer' : undefined} />}
        <StatCard icon={Gauge} label="Average match" value={stats.average} hint={stats.average != null ? 'out of 100' : 'no match scores yet'} />
      </ul>
    </header>
  )
}

/** Explains the run: in progress, stopped early (partial), failed. Renders nothing for a healthy completed run. */
const RUN_REASONS = {
  provider_rate_limited: 'A provider reached its rate limit or credit quota. Check your provider balance before trying again.',
  provider_credentials: 'A provider rejected your credentials. Check your connections in Profile.',
  provider_unavailable: 'A provider could not complete a required step. Try again later.',
  unsupported_model_settings: 'The AI provider rejected the selected model or its settings. Check the model in Profile.',
  invalid_model_output: 'The AI provider returned an unexpected result. Check your selected model before trying again.',
  budget_exhausted: 'The run reached its provider budget.',
}

export function RunBanner({ runState, request, leadCount, buyerCount, onEdit }) {
  const summary = request?.result_summary
  if (summary) {
    const { outcome, accepted, requested, needs_review: review, reason_codes: codes = [], enrichment } = summary
    const failed = outcome === 'failed'
    const direct = request.request_type === 'direct_companies'
    const heading = failed ? 'This run stopped before any companies qualified'
      : outcome === 'empty' ? (direct ? 'No supplied companies resolved' : 'No companies matched')
      : `${accepted} of ${requested} companies ${direct ? 'resolved' : 'qualified'}`
    const reasons = codes.map((code) => RUN_REASONS[code]).filter(Boolean)
    return (
      <div role={failed ? 'alert' : 'status'} className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border-l-2 border-primary-500 bg-head px-3 py-2">
        <p className="text-sm font-semibold text-ink">{heading}</p>
        {failed && request.failure_reason ? <p className="text-sm text-muted">{request.failure_reason}</p>
          : reasons.map((reason) => <p key={reason} className="text-sm text-muted">{reason}</p>)}
        {review > 0 && <p className="text-sm text-muted">{review} {review === 1 ? 'company needs' : 'companies need'} review.</p>}
        {enrichment && <p className="text-sm text-muted">
          {enrichment.status === 'not_requested' ? 'Company research only. Buyer lookup was skipped.'
            : `Enrichment finished for ${enrichment.completed} of ${enrichment.total} companies.`}
          {enrichment.status === 'partial' && enrichment.pending_stages?.length > 0 &&
            ` Incomplete stages include ${enrichment.pending_stages.map((stage) => stage.replaceAll('_', ' ')).join(', ')}.`}
          {enrichment.status === 'complete' && accepted > 0 && buyerCount === 0 &&
            ' No matching decision makers were confirmed.'}
        </p>}
        {(failed || outcome === 'empty') && <Button variant="secondary" size="sm" className="mt-2" onClick={onEdit}>Edit request</Button>}
      </div>
    )
  }
  if (runState === 'running') {
    return (
      <div role="status" className="card mb-5 flex items-start gap-3 p-4 ring-1 ring-primary-500/20">
        <Loader2 aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 animate-spin text-primary-700 dark:text-primary-300" />
        <div className="min-w-0">
          <p className="text-sm font-semibold text-ink">Run in progress</p>
          <p className="mt-0.5 text-sm text-muted">
            {leadCount > 0 ? `${leadCount} ${leadCount === 1 ? 'company' : 'companies'} found so far. ` : 'Searching and scoring companies. '}
            This page updates by itself; you can leave and come back.
          </p>
        </div>
      </div>
    )
  }
  if (runState === 'partial') {
    return (
      <div role="alert" className="mb-5 rounded-2xl border border-line border-l-4 border-l-warn bg-warn-soft p-4 shadow-soft">
        <div className="flex items-start gap-3">
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-warn" />
          <div className="min-w-0">
            <p className="text-sm font-semibold text-ink">Run stopped early, {leadCount} {leadCount === 1 ? 'lead was' : 'leads were'} kept</p>
            <p className="mt-0.5 text-sm text-ink break-words">{request.failure_reason || 'No further details were recorded.'}</p>
            <p className="mt-1.5 text-sm text-muted">Use or export what was found. To find more, fix the cause above and start a new run.</p>
          </div>
        </div>
      </div>
    )
  }
  if (runState === 'failed') {
    return (
      <div role="alert" className="mb-5 rounded-2xl border border-line border-l-4 border-l-bad bg-bad-soft p-4 shadow-soft">
        <div className="flex items-start gap-3">
          <XCircle aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-bad" />
          <div className="min-w-0">
            <p className="text-sm font-semibold text-ink">This run failed and found no leads</p>
            <p className="mt-0.5 text-sm text-ink break-words">{request.failure_reason || 'No further details were recorded.'}</p>
            <p className="mt-1.5 text-sm text-muted">
              Fix the cause above{/key|quota|limit/i.test(request.failure_reason || '') && <> (keys and usage live in <Link to="/profile" className="font-semibold text-primary-700 underline dark:text-primary-300">Account settings</Link>)</>}, then edit the request and start a new run.
            </p>
            <Button variant="secondary" size="sm" className="mt-3" onClick={onEdit}>Edit request</Button>
          </div>
        </div>
      </div>
    )
  }
  return null
}
