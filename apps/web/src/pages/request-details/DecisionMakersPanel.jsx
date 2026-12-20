import { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { Download, Loader2, RefreshCw, Users } from 'lucide-react'
import { api } from '../../api'
import { decorateDecisionMakerContacts } from '../../utils/decisionMakers'
import { Button, EmptyState, ErrorState, useToast } from '../../components/kit'
import { leadKey, leadName, matchScore, PAGE_SIZE, pageSlice } from './leadHelpers'
import { domainOf } from './signals'
import { Dash, EmailStatusBadge, ExtLink, ScoreBar, SearchInput, SelectFilter, Tag } from './ui'
import { formatChecked } from './emailStatus'
import Provenance from '../../components/Provenance'
import ExportMenu from './ExportMenu'
import { EnrollDialog } from '../Outreach'
import { enrichApi, outreachApi } from '../../api.p3'

const SENIORITY = {
  'C-Level': (t) => /chief|cxo|\bceo\b|\bcto\b|\bcro\b|\bcfo\b|\bcoo\b/.test(t),
  VP: (t) => /\bvp\b|vice president/.test(t),
  Director: (t) => t.includes('director'),
  Manager: (t) => t.includes('manager'),
}

const lookupReasons = {
  suppressed: 'This contact or company is suppressed.',
  contact_changed: 'The contact changed during lookup. Refresh and try again.',
  finder_unavailable: 'The email finder did not respond. Check your provider settings.',
  finder_not_configured: 'Connect an email finder in Settings.',
  missing_company_or_name: 'A company domain and contact name are required for lookup.',
  unconfirmed_address: 'The finder could not confirm a named work address.',
  no_match: 'No work email was found.',
}

function contactKey(contact) {
  return contact.id || contact._id || contact.name
}

function verificationMethod(method) {
  if (!method) return ''
  if (method.startsWith('provider:')) return method.split(':')[1]
  return { dns_mx: 'DNS mail records', dns_implicit_mx: 'DNS address records', smtp_rcpt: 'SMTP mailbox check',
    syntax_check: 'Address syntax', disposable: 'Disposable address check' }[method] || ''
}

/** Decision makers for one company at a time, with filters and server exports. */
export default function DecisionMakersPanel({ leads, dmDataMap, dmLoading, dmError, onRefresh, company: selectedCompany, onSelectCompany, personaOptions, requestId, isRunning }) {
  const toast = useToast()
  const [search, setSearch] = useState('')
  const [companySearch, setCompanySearch] = useState('')
  const [seniority, setSeniority] = useState('All')
  const [persona, setPersona] = useState('All')
  const [withEmail, setWithEmail] = useState(false)
  const [selected, setSelected] = useState([])
  const [page, setPage] = useState(1)
  const [enrollOpen, setEnrollOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [sequences, setSequences] = useState([])
  const [hasFinder, setHasFinder] = useState(false)
  const [canFallback, setCanFallback] = useState(false)
  const [allowFallback, setAllowFallback] = useState(false)
  const [lookupStatus, setLookupStatus] = useState({})
  useEffect(() => {
    let active = true
    enrichApi.keys().then((r) => {
      if (!active) return
      const finders = ['hunter', 'pdl'].filter((id) => r?.providers?.some((p) => p.provider === id && p.byo_key))
      setHasFinder(finders.length > 0)
      setCanFallback(finders.length === 2)
    }).catch(() => {})
    return () => { active = false }
  }, [])
  useEffect(() => {
    if (!enrollOpen) return
    outreachApi.sequences().then((r) => setSequences(r?.sequences || [])).catch(() => setSequences([]))
  }, [enrollOpen])

  const hasServerData = Object.keys(dmDataMap).length > 0
  const countFor = (l) => dmDataMap[leadKey(l)]?.length ?? l.decision_makers?.length ?? 0
  const lead = leads.find((l) => leadKey(l) === selectedCompany)
    || leads.find((l) => countFor(l) > 0)
    || leads.find((l) => l.qualification_status === 'accepted')
    || leads[0]
  const leadId = lead?.id || lead?._id
  const company = leadName(lead)
  const key = leadKey(lead)

  const contacts = useMemo(
    () => decorateDecisionMakerContacts((hasServerData ? dmDataMap[key] : null) ?? lead?.decision_makers ?? [], { leadMatchScore: lead?.match_score, personaOptions }),
    [hasServerData, dmDataMap, key, lead, personaOptions],
  )

  const total = leads.reduce((n, l) => n + countFor(l), 0)
  const skipped = lead?.qualification_status === 'needs_review'

  const term = search.toLowerCase()
  const shown = contacts.filter((c) => {
    const title = (c.title || '').toLowerCase()
    if (term && !(c.name || '').toLowerCase().includes(term) && !title.includes(term)) return false
    if (seniority !== 'All' && !SENIORITY[seniority](title)) return false
    if (persona !== 'All' && (c.persona_label || 'Influencer') !== persona) return false
    if (withEmail && !c.email) return false
    return true
  })
  const { visible, remaining } = pageSlice(shown, page)
  const reset = (fn) => (v) => { fn(v); setPage(1) }

  const companyLabel = (l) => [leadName(l), domainOf(l.url) || l.location].filter(Boolean).join(' · ')
  const companyList = leads.filter((l) => companyLabel(l).toLowerCase().includes(companySearch.toLowerCase()))
  const chooseCompany = (id) => {
    onSelectCompany(id)
    setSelected([])
    setAllowFallback(false)
    setPage(1)
  }
  const toggle = (key) => setSelected(selected.includes(key) ? selected.filter((n) => n !== key) : [...selected, key])
  const allSelected = visible.length > 0 && visible.every((c) => selected.includes(contactKey(c)))

  const outreachContacts = contacts
    .filter((c) => selected.includes(contactKey(c)) && (c.id || c._id))
    .map((c) => ({ ...c, company: lead?.title || company, decision_maker_id: c.id || c._id }))

  const checkEmail = async (contact, find) => {
    const id = contact.id || contact._id
    setLookupStatus((state) => ({ ...state, [id]: { busy: true, text: find ? 'Finding work email…' : 'Verifying email…' } }))
    let message
    try {
      if (find) {
        const response = canFallback && allowFallback
          ? await enrichApi.findWorkEmail(leadId, id, true)
          : await enrichApi.findWorkEmail(leadId, id)
        const result = response.results?.[0]
        message = result?.found ? `Work email found using ${result.email_source || result.provider}.` : lookupReasons[result?.reason] || lookupReasons.no_match
        if (result?.found) await onRefresh()
      } else {
        await enrichApi.verifyContactEmail(id)
        await onRefresh()
        message = 'Email verification updated.'
      }
    } catch (err) {
      message = err.message || 'Could not check this email.'
    } finally {
      setLookupStatus((state) => ({ ...state, [id]: { busy: false, text: message } }))
    }
  }

  const exportCsv = async () => {
    setExporting(true)
    try {
      await api.exportDecisionMakers(requestId, 'csv', leadId)
    } catch (err) {
      toast.push({ type: 'error', message: err.message || 'Could not export this company.' })
    } finally {
      setExporting(false)
    }
  }

  if (leads.length === 0) {
    return isRunning ? (
      <div role="status" className="flex flex-col items-center rounded-lg border border-line bg-surface px-6 py-14 text-center">
        <Loader2 aria-hidden="true" className="mb-3 h-6 w-6 animate-spin text-primary-700 dark:text-primary-300" />
        <h2 className="text-base font-semibold text-ink">Waiting for companies</h2>
        <p className="mt-1 max-w-sm text-sm text-muted">Decision makers appear once companies have been found.</p>
      </div>
    ) : (
      <div className="rounded-lg border border-line bg-surface"><EmptyState icon={Users} title="No decision makers" description="This run has no companies, so there are no contacts to show." /></div>
    )
  }

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted"><span className="tabular-nums font-semibold text-ink">{total}</span> contacts across <span className="tabular-nums font-semibold text-ink">{leads.length}</span> companies</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" loading={dmLoading} onClick={onRefresh}>
            {!dmLoading && <RefreshCw aria-hidden="true" className="h-4 w-4" />}
            Refresh
          </Button>
          <Button variant="secondary" onClick={exportCsv} loading={exporting} disabled={!leadId || contacts.length === 0}>
            {!exporting && <Download aria-hidden="true" className="h-4 w-4" />}
            This company (CSV)
          </Button>
          <ExportMenu label="Export all" exporter={(format) => api.exportDecisionMakers(requestId, format)} />
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[16rem_1fr]">
        <div>
          <label className="lg:hidden">
            <span className="mb-1 block text-xs text-muted">Company</span>
            <SelectFilter label="Company" value={key} onChange={chooseCompany} options={leads.map((l) => ({ value: leadKey(l), label: `${companyLabel(l)} (${countFor(l)})` }))} className="w-full" />
          </label>
          <div className="hidden rounded-lg border border-line bg-surface lg:block">
            <div className="border-b border-line p-2">
              <SearchInput value={companySearch} onChange={setCompanySearch} placeholder="Search companies" />
            </div>
            <ul className="max-h-[32rem] overflow-y-auto p-1">
              {companyList.map((l) => {
                const id = leadKey(l)
                const active = id === key
                return (
                  <li key={id}>
                    <button type="button" aria-current={active || undefined} onClick={() => chooseCompany(id)} className={clsx('flex min-h-10 w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-sm', active ? 'bg-primary-50 font-semibold text-primary-800 dark:bg-primary-950/60 dark:text-primary-300' : 'text-ink hover:bg-head')}>
                      <span className="min-w-0 break-words">{companyLabel(l)}</span>
                      <span className="shrink-0 text-xs tabular-nums text-muted">{countFor(l)} · {Math.round(matchScore(l))}</span>
                    </button>
                  </li>
                )
              })}
              {companyList.length === 0 && <li className="px-2.5 py-3 text-sm text-muted">No companies match.</li>}
            </ul>
          </div>
        </div>

        <div className="min-w-0">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <SearchInput value={search} onChange={reset(setSearch)} placeholder="Search contacts" className="min-w-[12rem] flex-1 sm:max-w-xs" />
            <SelectFilter label="Seniority" value={seniority} onChange={reset(setSeniority)} options={[{ value: 'All', label: 'Any seniority' }, ...Object.keys(SENIORITY)]} />
            <SelectFilter label="Persona" value={persona} onChange={reset(setPersona)} options={[{ value: 'All', label: 'Any persona' }, ...personaOptions]} />
            <label className="flex h-10 items-center gap-2 text-sm text-ink">
              <input type="checkbox" checked={withEmail} onChange={(e) => reset(setWithEmail)(e.target.checked)} className="h-4 w-4 accent-primary-600" />
              With email only
            </label>
          </div>

          {canFallback && contacts.some((c) => !c.email) && (
            <label className="mb-3 flex items-center gap-2 rounded-lg bg-head p-3 text-sm text-ink">
              <input type="checkbox" checked={allowFallback} onChange={(e) => setAllowFallback(e.target.checked)} className="h-4 w-4 shrink-0 accent-primary-600" />
              Try People Data Labs if Hunter cannot confirm a work email. This may use an extra credit for each lookup.
            </label>
          )}
          {dmError ? (
            <div className="rounded-lg border border-line bg-surface"><ErrorState title="Could not load decision makers" message={dmError} onRetry={onRefresh} /></div>
          ) : dmLoading && contacts.length === 0 ? (
            <div role="status" className="flex items-center justify-center gap-2 rounded-lg border border-line bg-surface py-14 text-sm text-muted"><Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />Loading contacts</div>
          ) : contacts.length === 0 && skipped ? (
            <EmptyState icon={Users} title="Company needs review" description="Buyer lookup was skipped because Quarry could not confirm this company matched the request." />
          ) : contacts.length === 0 && isRunning && lead?.people_status !== 'no_match' ? (
            <EmptyState icon={Users} title="Looking for decision makers" description="This run is still in progress." />
          ) : contacts.length === 0 && lead?.people_status === 'incomplete' ? (
            <EmptyState icon={Users} title="Buyer lookup incomplete" description="Check the run details and your provider limits before trying again." />
          ) : contacts.length === 0 ? (
            <div className="rounded-lg border border-line bg-surface"><EmptyState icon={Users} title="No contacts for this company" description="Quarry could not confirm a named person in a matching role at this company." /></div>
          ) : shown.length === 0 ? (
            <div className="rounded-lg border border-line bg-surface"><EmptyState title="No contacts match" description="Try clearing a filter." /></div>
          ) : (
            <>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted" aria-live="polite">
                <span>Showing <span className="tabular-nums">{visible.length}</span> of <span className="tabular-nums">{shown.length}</span> contacts at {company}, most relevant first</span>
                <label className="flex h-10 items-center gap-2 text-sm text-ink">
                  <input type="checkbox" checked={allSelected} onChange={() => setSelected(allSelected ? selected.filter((n) => !visible.some((c) => contactKey(c) === n)) : [...new Set([...selected, ...visible.map(contactKey)])])} className="h-4 w-4 accent-primary-600" />
                  Select all shown
                </label>
              </div>
              <ul className="divide-y divide-line rounded-lg border border-line bg-surface">
                {visible.map((c, i) => {
                  const email = c.email
                  const contactId = c.id || c._id
                  const status = lookupStatus[contactId]
                  return (
                    <li key={contactId || `${c.name}-${i}`} className="flex items-start gap-1 px-2 py-2.5 sm:px-3">
                      <label className="flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center md:h-8 md:w-8">
                        <input type="checkbox" checked={selected.includes(contactKey(c))} onChange={() => toggle(contactKey(c))} aria-label={`Select ${c.name}`} className="h-4 w-4 accent-primary-600" />
                      </label>
                      <div className="grid min-w-0 flex-1 gap-x-4 gap-y-1 md:grid-cols-[1.4fr_1fr_auto] md:items-center">
                        <div className="min-w-0">
                          <p className="text-sm font-semibold text-ink break-words">{c.name}</p>
                          <p className="text-xs text-muted break-words">{c.title || <Dash />}</p>
                          {c.snippet && (
                            <details className="mt-1 max-w-lg text-xs text-muted">
                              <summary className="cursor-pointer font-medium text-ink">Role context</summary>
                              <p className="mt-1 break-words leading-5">{c.snippet}</p>
                              <p className="mt-1">Check the source for recent changes before contacting this person.</p>
                            </details>
                          )}
                          <p className="mt-0.5 flex flex-wrap gap-x-3 text-xs">
                            {email ? <a href={`mailto:${email}`} className="break-all text-primary-700 hover:underline dark:text-primary-300">{email}</a> : <span className="text-muted">No email</span>}
                            <ExtLink href={c.linkedin_url}>LinkedIn</ExtLink>
                            <Provenance provenance={c.provenance} field="title" label={c.name + "'s role"} />
                          </p>
                          {email && (
                            <p className="mt-1 flex flex-wrap items-center gap-1">
                              <EmailStatusBadge lead={c} showDate unconfirmedLabel />
                              <Provenance provenance={c.provenance} field="email" label={`${c.name}'s email`} />
                              {c.email_source_url ? <ExtLink href={c.email_source_url}>{c.email_source || 'Finder source'}</ExtLink> : c.email_source && <span className="text-xs text-muted">Found by {c.email_source}</span>}
                              {formatChecked(c.email_observed_at) && <span className="text-xs text-muted">Found {formatChecked(c.email_observed_at)}</span>}
                              {verificationMethod(c.email_verify_method) && <span className="text-xs text-muted">{verificationMethod(c.email_verify_method)}</span>}
                              {(c.email_type !== 'work' || c.email_status !== 'verified' || c.email_catch_all !== false) && <span className="text-xs text-warn">Needs review</span>}
                            </p>
                          )}
                          {contactId && !email && hasFinder && leadId && <div className="mt-2 flex flex-wrap items-center gap-2"><Button size="sm" variant="secondary" loading={status?.busy} onClick={() => checkEmail(c, true)} aria-label={`Find work email for ${c.name}`}>Find work email</Button><span className="text-xs text-muted">May use provider credits</span></div>}
                          {contactId && email && <Button className="mt-1" size="sm" variant="ghost" loading={status?.busy} onClick={() => checkEmail(c, false)} aria-label={`Verify email for ${c.name}`}>Verify email</Button>}
                          {status && <p role="status" className="mt-1 text-xs text-muted">{status.text}</p>}
                        </div>
                        <div className="flex flex-wrap items-center gap-2"><Tag>{c.persona_label || 'Influencer'}</Tag><span className="text-xs text-muted">{c.confidence_label} confidence</span></div>
                        <ScoreBar value={c.relevance_score ?? 0} label="Relevance" />
                      </div>
                    </li>
                  )
                })}
              </ul>
              {remaining > 0 && (
                <div className="mt-4 flex justify-center">
                  <Button variant="secondary" onClick={() => setPage(page + 1)}>Show {Math.min(PAGE_SIZE, remaining)} more ({remaining} left)</Button>
                </div>
              )}
            </>
          )}

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
            <span className="text-sm text-muted tabular-nums">{selected.length === 0 ? 'No contacts selected' : `${selected.length} ${selected.length === 1 ? 'contact' : 'contacts'} selected`}</span>
            <Button disabled={outreachContacts.length === 0} title={outreachContacts.length === 0 ? 'Select contacts to review for a sequence.' : undefined} onClick={() => setEnrollOpen(true)}>Add to sequence{outreachContacts.length > 0 ? ` (${outreachContacts.length})` : ''}</Button>
            <EnrollDialog open={enrollOpen} onClose={() => setEnrollOpen(false)} contacts={outreachContacts} sequences={sequences} onDone={() => setSelected([])} />
          </div>
        </div>
      </div>
    </div>
  )
}
