import { useEffect, useRef, useState } from 'react'
import CompanyLogo from '../../components/CompanyLogo'
import { AlertTriangle, Globe2, List, MailCheck, RefreshCw, Trash2 } from 'lucide-react'
import { api } from '../../api'
import IntentPanel from '../../components/intent/IntentPanel'
import { Button, Menu, useToast } from '../../components/kit'
import { contactOf, leadKey, leadName, matchScore } from './leadHelpers'
import { Dash, Drawer, EmailStatusBadge, ExtLink, Tag } from './ui'
import { actionItems } from './LeadActions'
import ListPicker from './ListPicker'
import { emailStatus, formatChecked } from './emailStatus'
import { domainOf } from './signals'
import Provenance from '../../components/Provenance'
import { LeadSignals } from './SignalChips'

function Stat({ label, children }) {
  return (
    <div className="rounded-lg border border-line p-3">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-1 break-words text-base font-semibold tabular-nums text-ink">{children || <Dash />}</dd>
    </div>
  )
}

const RETRY_POLL_MS = 2000
const RETRY_MAX_POLLS = 60

/**
 * Shown when the AI step failed for this lead: says why its fields are blank and offers a retry. The retry runs as a
 * background job; we poll it and reload the results when it finishes.
 */
function EnrichmentFailedNotice({ lead, leadId, onRetried }) {
  const toast = useToast()
  const [state, setState] = useState('idle') // idle | working
  const [message, setMessage] = useState(null)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])

  const retry = async () => {
    setState('working')
    setMessage(null)
    try {
      const { job_id: jobId } = await api.retryLeadEnrichment(String(leadId))
      for (let i = 0; i < RETRY_MAX_POLLS && alive.current; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, RETRY_POLL_MS))
        if (!alive.current) return
        const job = await api.getJob(jobId)
        if (job.status === 'succeeded') {
          if (job.result?.enrichment_failed) {
            setMessage(job.result.reason || 'It failed again. Check your AI provider settings and try again later.')
          } else {
            toast.push({ type: 'success', message: 'Enrichment finished.' })
            onRetried?.()
          }
          setState('idle')
          return
        }
        if (job.status === 'failed' || job.status === 'cancelled') {
          setMessage(job.error || 'The retry did not finish. Please try again.')
          setState('idle')
          return
        }
      }
      if (alive.current) {
        setMessage('This is taking longer than expected. It will keep running; reload in a moment.')
        setState('idle')
      }
    } catch (err) {
      if (!alive.current) return
      setMessage(err?.isNetworkError ? "Can't reach Quarry. Check your connection and try again." : 'Could not start the retry. Please try again.')
      setState('idle')
    }
  }

  return (
    <div role="alert" className="mb-5 rounded-xl border border-warn/30 bg-warn-soft p-3 text-warn">
      <div className="flex items-start gap-2">
        <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">Enrichment failed for this company</p>
          <p className="mt-0.5 break-words text-sm">
            {lead.enrichment_failure_reason || 'The AI step failed.'} Fields like industry, score and signals are blank because of this, not because nothing exists.
          </p>
          {message && <p className="mt-1 break-words text-sm font-medium" data-retry-message="">{message}</p>}
          <Button variant="secondary" size="sm" className="mt-2" loading={state === 'working'} onClick={retry} disabled={!leadId}>
            {state !== 'working' && <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />}
            {state === 'working' ? 'Retrying' : 'Retry enrichment'}
          </Button>
        </div>
      </div>
    </div>
  )
}

function Section({ title, children }) {
  return (
    <section className="mt-6">
      <h3 className="mb-2 text-sm font-semibold text-ink">{title}</h3>
      {children}
    </section>
  )
}

function Evidence({ provenance }) {
  const [open, setOpen] = useState(false)
  const fields = Object.entries(provenance || {}).filter(([, p]) => p?.source_url || p?.evidence_text || p?.evidence_status === 'provided')
  if (!fields.length) return <p className="mt-3 text-sm text-muted">No field sources recorded. Check the company website before approval.</p>
  return (
    <details className="mt-4 rounded-lg border border-line" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer px-3 py-2.5 text-sm font-semibold text-ink">Field evidence ({fields.length})</summary>
      {open && <dl className="divide-y divide-line border-t border-line text-sm">
        {fields.map(([field, p]) => (
          <div key={field} className="px-3 py-2">
            <dt className="font-semibold capitalize text-ink">{field.replaceAll('_', ' ')}</dt>
            <dd className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
              <span>{({ observed: 'Observed', inferred: 'Inferred', provided: 'Provided by user' })[p.evidence_status] || 'Source reference'}</span>
              <ExtLink className="break-all underline" href={p.source_url}>{domainOf(p.source_url)}</ExtLink>
              {formatChecked(p.retrieved_at) && <span>Retrieved {formatChecked(p.retrieved_at)}</span>}
            </dd>
            {p.evidence_text && <dd className="mt-1 break-words text-ink"><blockquote>{p.evidence_text}</blockquote></dd>}
          </div>
        ))}
      </dl>}
    </details>
  )
}

/** One lead in full. Opens as a side panel; Escape or the close button dismisses it. */
export default function LeadDrawer({ lead, requestId, flags, onToggleFlag, onClose, onPatch, onViewDecisionMakers, onRefresh }) {
  const toast = useToast()
  const [verifying, setVerifying] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  if (!lead) return null

  const name = leadName(lead)
  const contact = contactOf(lead)
  const email = lead.email || lead.contact_email
  const leadId = lead._id || lead.id
  const canVerify = Boolean(email) && Boolean(leadId)
  const prov = lead.provenance

  const verify = async () => {
    if (verifying) return
    setVerifying(true)
    try {
      const res = await api.verifyAndSaveLeadEmail(String(leadId))
      onPatch(lead._originalIndex, { email_verified: res.verified, email_confidence: res.confidence, email_status: res.status, email_checked_at: res.checked_at, email_status_reason: res.reason })
    } catch (err) {
      console.error('Email verification failed:', err)
      toast.push({ type: 'error', message: 'Could not verify this email. Please try again.' })
    } finally {
      setVerifying(false)
    }
  }

  const rejected = Boolean(lead.rejected_at)
  const toggleReject = async () => {
    if (rejecting || !leadId) return
    setRejecting(true)
    try {
      if (rejected) await api.restoreLead(String(leadId))
      else await api.rejectLead(String(leadId))
      onPatch(lead._originalIndex, { rejected_at: rejected ? null : new Date().toISOString() })
      toast.push({ type: 'success', message: rejected ? 'Lead restored.' : 'Lead rejected. It will be deleted in 30 days unless you restore it.' })
    } catch (err) {
      toast.push({ type: 'error', message: err.message || 'Could not update this lead.' })
    } finally {
      setRejecting(false)
    }
  }

  const tech = Array.isArray(lead.tech_stack) ? lead.tech_stack : []
  const signals = Array.isArray(lead.signals) ? lead.signals : []

  return (
    <Drawer
      open
      onClose={onClose}
      title={name}
      icon={<CompanyLogo name={name} website={lead.url} size="h-11 w-11" />}
      subtitle={<>{lead.industry || 'Industry not available'} <Provenance provenance={prov} field="company_name" label="the company name" /></>}
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          {onViewDecisionMakers && <Button variant="secondary" onClick={onViewDecisionMakers}>View decision makers</Button>}
          <Menu
            label="Add to list"
            align="right"
            buttonClassName="inline-flex h-10 items-center gap-2 rounded-md border border-line bg-surface px-4 text-sm font-semibold text-ink hover:bg-head"
            button={<><List aria-hidden="true" className="h-4 w-4" />Add to list</>}
            panelClassName="!bottom-full !top-auto !mt-0 mb-2"
          >
            {({ close }) => <ListPicker leadIds={[leadId]} onDone={close} />}
          </Menu>
        </div>
      }
    >
      {lead.enrichment_failed && <EnrichmentFailedNotice lead={lead} leadId={leadId} onRetried={onRefresh} />}
      {lead.qualification_status === 'needs_review' && !lead.enrichment_failed && (
        <p className="mb-3 text-sm text-muted">
          {({
            identity_unconfirmed: 'The company identity could not be confirmed from its website.',
            buyer_fit_unconfirmed: 'The website did not show how this company would use the offering.',
            not_a_buyer: 'The website did not match the target customer profile.',
            required_location_unconfirmed: 'The website evidence did not confirm the required location.',
            required_industry_unconfirmed: 'The website evidence did not confirm the required industry.',
            required_activity_unconfirmed: 'The website evidence did not confirm the required business activity.',
          })[lead.qualification_reason] || 'This company needs a manual review.'}
        </p>
      )}

      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Fit">{lead.qualification_status === 'needs_review' ? 'Needs review' : lead.company_origin === 'provided'
          ? 'Provided by user' : lead.match_score != null ? Math.round(matchScore(lead)) : null}</Stat>
        <Stat label="Employees">{lead.employee_size_estimate}</Stat>
        <Stat label="Growth">{lead.growth}</Stat>
        <Stat label="Funding">{lead.funding_stage}</Stat>
      </dl>

      {lead.match_explanation && (
        <Section title="Why it matches">
          <p className="text-sm text-ink break-words">{lead.match_explanation}<Provenance provenance={prov} field={['buyer_fit', 'activity']} label="the business activity" /></p>
        </Section>
      )}

      <Evidence provenance={prov} />
      <Section title="Your review">
        <p className="text-sm text-muted">
          {[flags.saved && 'Saved', flags.excluded && 'Excluded', flags.valid && 'Approved', flags.invalid && 'Declined'].filter(Boolean).join(', ') || 'No decision yet.'}
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          {actionItems(flags).map(({ kind, label, Icon }) => (
            <Button key={kind} variant={kind === 'valid' && !flags.valid ? 'solid' : 'secondary'} size="sm" onClick={() => onToggleFlag(leadKey(lead), kind)}>
              <Icon aria-hidden="true" className="h-3.5 w-3.5" />
              {label}
            </Button>
          ))}
          <Button variant="ghost" size="sm" loading={rejecting} onClick={toggleReject} className={rejected ? undefined : 'text-bad hover:text-bad'}>
            {!rejecting && <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />}
            {rejected ? 'Restore lead' : 'Reject lead'}
          </Button>
        </div>
        {rejected && <p className="mt-2 text-xs text-muted">Rejected. This lead and its contacts are deleted 30 days after rejection.</p>}
      </Section>

      {onViewDecisionMakers && <Section title="Contact">
        <div className="rounded-lg border border-line p-3">
          {contact.name && (
            <p className="text-sm text-ink break-words">
              <span className="font-semibold">{contact.name}</span>
              {contact.title && <span className="text-muted">, {contact.title}</span>}
              <Provenance provenance={prov} field={['contact_name', 'contact_title']} label="the contact name" className="ml-1" />
            </p>
          )}
          {email ? (
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <a href={`mailto:${email}`} className="break-all text-sm text-primary-700 hover:underline dark:text-primary-300">{email}</a>
              <Provenance provenance={prov} field={['contact_email', 'email']} label="the email" />
              <EmailStatusBadge lead={lead} showDate />
              {canVerify && (
                <Button variant="secondary" size="sm" loading={verifying} onClick={verify}>
                  {!verifying && <MailCheck aria-hidden="true" className="h-3.5 w-3.5" />}
                  {emailStatus(lead).key === 'unchecked' ? 'Verify email' : 'Re-check'}
                </Button>
              )}
            </div>
          ) : (
            <p className="mt-1 text-sm text-muted">No email address found. <EmailStatusBadge lead={lead} className="ml-1" /></p>
          )}
          {email && <p className="mt-1 text-xs text-muted">{emailStatus(lead).reason || emailStatus(lead).hint}</p>}
          {lead.phone && <p className="mt-1 text-sm text-ink">{lead.phone}<Provenance provenance={prov} field={['contact_phone', 'phone']} label="the phone number" className="ml-1" /></p>}
        </div>
      </Section>}

      <Section title="Company">
        <dl className="grid grid-cols-[6rem_1fr] gap-x-3 gap-y-2 text-sm">
          <dt className="text-muted">Location</dt>
          <dd className="break-words text-ink">{lead.location || <Dash />}{lead.location && <Provenance provenance={prov} field={['location', 'headquarters']} label="the location" className="ml-1" />}</dd>
          {lead.region && (
            <>
              <dt className="text-muted">Data region</dt>
              <dd className="text-ink">
                <span data-region={lead.region} className="inline-flex items-center gap-1 rounded-full bg-warn-soft px-2 py-0.5 text-xs font-semibold text-warn">
                  <Globe2 aria-hidden="true" className="h-3 w-3" />
                  {lead.region}
                </span>
                {lead.region_note && <p className="mt-1 text-xs text-muted">{lead.region_note}</p>}
              </dd>
            </>
          )}
          <dt className="text-muted">Source</dt>
          <dd className="break-all text-ink">{lead.source_url ? <ExtLink href={lead.source_url}>{lead.source_url}</ExtLink> : <Dash />}</dd>
          <dt className="text-muted">Links</dt>
          <dd className="flex flex-wrap gap-x-4 gap-y-1">
            {[['Website', lead.url], ['LinkedIn', lead.linkedin_url], ['Crunchbase', lead.crunchbase_url], ['X', lead.x_url || lead.twitter_url]].filter(([, href]) => href).map(([label, href]) => (
              <ExtLink key={label} href={href}>{label}</ExtLink>
            ))}
            {![lead.url, lead.linkedin_url, lead.crunchbase_url, lead.x_url, lead.twitter_url].some(Boolean) && <Dash />}
          </dd>
        </dl>
      </Section>

      <Section title="Company facts">
        <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-2 text-sm">
          {[['Industry', lead.industry, 'industry'], ['Employees', lead.employee_size_estimate, 'employee_size_estimate'], ['Funding', lead.funding_stage, 'funding_stage'], ['Growth', lead.growth, 'growth']].map(([label, value, field]) => (
            <div key={field} className="contents">
              <dt className="text-muted">{label}</dt>
              <dd className="break-words text-ink">{value || <Dash />}{value && <Provenance provenance={prov} field={field} label={`the ${label.toLowerCase()}`} className="ml-1" />}</dd>
            </div>
          ))}
        </dl>
      </Section>

      <Section title="Technology">
        {tech.length > 0 && <p className="mb-1.5 text-xs text-muted">Detected from the website<Provenance provenance={prov} field="tech_stack" label="the technology list" className="ml-1" /></p>}
        {tech.length > 0 ? <div className="flex flex-wrap gap-1.5">{tech.map((t, i) => <Tag key={i}>{t}</Tag>)}</div> : <p className="text-sm text-muted">No technology detected.</p>}
      </Section>

      <Section title="Detected signals">
        <LeadSignals leadId={leadId} />
      </Section>

      <Section title="Growth signals">
        {signals.length > 0 ? <div className="flex flex-wrap gap-1.5">{signals.map((s, i) => <Tag key={i}>{s}</Tag>)}</div> : <p className="text-sm text-muted">No growth signals found.</p>}
      </Section>

      <div className="mt-6 border-t border-line pt-6">
        <IntentPanel key={lead._originalIndex} lead={lead} requestId={requestId} leadIndex={lead._originalIndex} onUpdate={(data) => onPatch(lead._originalIndex, data)} />
      </div>
    </Drawer>
  )
}
