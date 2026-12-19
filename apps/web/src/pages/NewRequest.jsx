import { useState, useEffect, useRef } from 'react'
import { useNavigate, useParams, Link } from 'react-router-dom'
import { ArrowRight, ArrowLeft, CheckCircle2, AlertTriangle, Sparkles, Save } from 'lucide-react'
import { api } from '../api'
import { useLeads } from '../context/LeadContext'
import { UI } from '../config/constants'
import { Button, Field, PageHeader, useToast } from '../components/kit'
import SourceTabs from '../components/request/SourceTabs'
import AdditionalDetails from '../components/request/AdditionalDetails'
import IcpCard from '../components/request/IcpCard'
import StepTransition from '../components/request/StepTransition'
import ResearchMode from '../components/request/ResearchMode'
import LaunchCostPanel from '../components/request/LaunchCostPanel'
import Reveal from '../components/motion/Reveal'
import SearchKeyNotice, { useSearchKey } from './requests/SearchKeyNotice'
import CommandPalette from './requests/CommandPalette'

const MAX_LEADS = 200
const LEAD_COUNT_ERROR = `Enter a whole number between 1 and ${MAX_LEADS}.`
const DIMENSION_KEYS = ['firmographic', 'technographic', 'team_structure', 'buying_signals', 'compliance', 'deployment_pref']

const errorText = (err, fallback) => (err?.isNetworkError ? "Couldn't reach Quarry. Check your connection and try again." : err?.message || fallback)
const normalizeWebsite = (value) => /^https?:\/\//i.test(value)
  ? value.replace(/^https?/i, (scheme) => scheme.toLowerCase())
  : `https://${value}`

function InlineError({ children }) {
  return (
    <div role="alert" className="flex items-start gap-2 rounded-md bg-bad-soft p-3 text-sm text-bad">
      <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
      <span className="min-w-0 break-words">
        {children}
      </span>
    </div>
  )
}

export default function NewRequest() {
  const { id } = useParams()
  return <RequestEditor key={id} requestId={id} />
}

function RequestEditor({ requestId }) {
  const navigate = useNavigate()
  const toast = useToast()
  const { refreshRequests, requests } = useLeads()
  const searchKey = useSearchKey()

  // Quick switcher (Ctrl/Cmd+K)
  const [showCommandPalette, setShowCommandPalette] = useState(false)
  const [paletteSearch, setPaletteSearch] = useState('')

  useEffect(() => {
    const handleKeyDown = (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault()
        setShowCommandPalette((prev) => !prev)
      }
      if (e.key === 'Escape') setShowCommandPalette(false)
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [])

  const currentRequest = requests?.find((r) => r && String(r.id || r._id || '') === String(requestId))

  const paletteQuery = paletteSearch.toLowerCase()
  const filteredRequests =
    requests?.filter(
      (r) =>
        r &&
        ((r.title || r.name || '').toLowerCase().includes(paletteQuery) ||
          (r.primary_goal || r.goal || '').toLowerCase().includes(paletteQuery) ||
          (r.description || '').toLowerCase().includes(paletteQuery)),
    ) || []

  // Wizard state
  const [step, setStep] = useState(1)
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [checkingConsistency, setCheckingConsistency] = useState(false)
  const [errors, setErrors] = useState({})
  const [consistencyResult, setConsistencyResult] = useState(null)
  const userOverrodeStep = useRef(false)
  const pendingSave = useRef(Promise.resolve())
  const saveDraft = (payload) => {
    const write = pendingSave.current.then(() => api.updateLeadRequest(requestId, payload))
    // A later edit or launch carries its own full snapshot, even after a failed save.
    pendingSave.current = write.catch(() => {})
    return write
  }
  const draftHydrated = useRef(false)
  const editedDraft = useRef(false)
  const [launched, setLaunched] = useState(false)

  // Source tab state
  const [activeTab, setActiveTab] = useState('describe')
  const [description, setDescription] = useState('')
  const [websiteUrlInput, setWebsiteUrlInput] = useState('')
  const [scrapedUrls, setScrapedUrls] = useState([])
  const [scraping, setScraping] = useState(false)
  const [uploadedFiles, setUploadedFiles] = useState([])

  const [productName, setProductName] = useState('')
  const [leadCountOverride, setLeadCountOverride] = useState(null)
  const savedLeadCount = currentRequest?.product_intake?.num_leads ?? 10
  const numLeads = leadCountOverride && leadCountOverride.requestId === requestId
    ? leadCountOverride.value
    : savedLeadCount

  const [details, setDetails] = useState({
    productCategory: '', oneLiner: '', deploymentModel: '',
    primaryValueProp: '', pricingModel: '', currentCustomers: '',
    existingCompetitors: '', dealSizeAcv: '', targetGeographies: [],
    productDescription: '',
  })

  // ICP state
  const [researchMode, setResearchMode] = useState('standard')
  const [generatedIntake, setGeneratedIntake] = useState(null)
  const [icpDimensions, setIcpDimensions] = useState({ firmographic: '', technographic: '', team_structure: '', buying_signals: '', compliance: '', deployment_pref: '' })
  const [editingCard, setEditingCard] = useState(null)
  const [editDraft, setEditDraft] = useState('')

  const mainRef = useRef(null)
  // The submit buttons live in the footer, so bring a new error into view.
  useEffect(() => {
    mainRef.current?.querySelector('[role="alert"]')?.scrollIntoView?.({ block: 'nearest' })
  }, [errors])

  const busy = loading || submitting || saving || checkingConsistency

  // Redirect to the list a few seconds after launching.
  useEffect(() => {
    if (!launched) return undefined
    const timer = setTimeout(() => navigate('/lead-requests'), UI.REQUEST_REDIRECT_MS)
    return () => clearTimeout(timer)
  }, [launched, navigate])

  // Load a saved draft before this editor has generated its own intake.
  useEffect(() => {
    if (!currentRequest || draftHydrated.current || editedDraft.current || generatedIntake?.requestId === requestId) return
    draftHydrated.current = true
    setResearchMode(currentRequest.research_mode || 'standard')
    if (currentRequest.title) {
      const name = currentRequest.title.endsWith(' Lead Request') ? currentRequest.title.slice(0, -13) : currentRequest.title
      setProductName((prev) => prev || name)
    }
    if (currentRequest.product_intake?.product_description || currentRequest.description) {
      setDescription((prev) => prev || currentRequest.product_intake?.product_description || currentRequest.description)
    }
    if (currentRequest.product_intake) {
      const pi = currentRequest.product_intake
      if (pi.product_name) setProductName((prev) => prev || pi.product_name)
      setDetails((d) => ({
        productCategory: pi.product_category || d.productCategory,
        oneLiner: pi.one_liner || d.oneLiner,
        deploymentModel: pi.deployment_model || d.deploymentModel,
        primaryValueProp: pi.primary_value_prop || d.primaryValueProp,
        pricingModel: pi.pricing_model || d.pricingModel,
        currentCustomers: pi.current_customers || d.currentCustomers,
        existingCompetitors: pi.existing_competitors || d.existingCompetitors,
        dealSizeAcv: pi.deal_size_acv || d.dealSizeAcv,
        targetGeographies: pi.target_geographies ? (typeof pi.target_geographies === 'string' ? pi.target_geographies.split(', ') : pi.target_geographies) : d.targetGeographies,
        productDescription: '',
      }))
    } else {
      setDetails((d) => ({
        ...d,
        productCategory: currentRequest.business_type || d.productCategory,
        oneLiner: currentRequest.description || d.oneLiner,
        dealSizeAcv: currentRequest.target_team_size || d.dealSizeAcv,
        targetGeographies: currentRequest.target_location ? currentRequest.target_location.split(', ') : d.targetGeographies,
        productDescription: '',
      }))
    }
    if (currentRequest.icp_dimensions) {
      setIcpDimensions(currentRequest.icp_dimensions)
      if (!userOverrodeStep.current) {
        const pi = currentRequest.product_intake
        const hasValidIntake = pi && pi.product_name && pi.product_name.trim() !== '' && pi.product_name !== 'Generic Product'
        if (hasValidIntake) setStep(2)
      }
    }
  }, [currentRequest, generatedIntake, requestId])

  const buildIntake = (source = {}) => ({
    product_name: productName.trim() || source.product_name || 'Generic Product',
    product_category: details.productCategory || source.product_category || '',
    one_liner: details.oneLiner || source.one_liner || description.trim().slice(0, 120),
    deployment_model: details.deploymentModel || source.deployment_model || '',
    primary_value_prop: details.primaryValueProp || source.primary_value_prop || '',
    pricing_model: details.pricingModel || source.pricing_model || '',
    current_customers: details.currentCustomers || source.current_customers || null,
    existing_competitors: details.existingCompetitors || source.existing_competitors || '',
    deal_size_acv: details.dealSizeAcv || source.deal_size_acv || '',
    target_geographies: (details.targetGeographies || []).join(', '),
    request_goal: 'net-new pipeline',
    product_description: [...new Set([
      description.trim(), details.productDescription, source.product_description || source.one_liner,
    ].filter(Boolean))].join('\n\n'),
    num_leads: leadsValid ? leadsCount : 10,
  })

  const leadsCount = parseInt(numLeads, 10)
  const leadsValid = Number.isInteger(leadsCount) && leadsCount >= 1 && leadsCount <= MAX_LEADS && String(numLeads).trim() === String(leadsCount)
  const reviewedIntake = generatedIntake && generatedIntake.requestId === requestId
    ? generatedIntake.payload
    : currentRequest?.product_intake
  const buildReviewedIntake = () => step === 1
    ? { ...reviewedIntake, ...buildIntake() }
    : { ...buildIntake(), ...reviewedIntake, num_leads: leadsValid ? leadsCount : 10 }
  const launchCriteria = researchMode === 'quick' ? { ...icpDimensions, target_roles: [] } : icpDimensions
  const validSearchLocale = ['search_country', 'search_language'].every((field) => (
    !icpDimensions[field] || /^[a-z]{2}$/i.test(icpDimensions[field])
  ))

  const handleSaveDraft = async () => {
    if (!requestId || saving) return
    setSaving(true)
    try {
      await saveDraft({
        research_mode: researchMode,
        product_intake: buildReviewedIntake(),
        icp_dimensions: icpDimensions,
        status: 'Draft',
      })
      await refreshRequests()
      toast.push({ type: 'success', message: 'Draft saved.' })
    } catch (err) {
      toast.push({ type: 'error', message: `Couldn't save the draft: ${errorText(err, 'unknown error')}` })
    } finally {
      setSaving(false)
    }
  }

  // Saves ICP changes made on step 2 in the background; tells the user if it did not work.
  const autoSaveIcp = (icp, mode = researchMode) => {
    if (!requestId || submitting) return
    saveDraft({ icp_dimensions: icp, research_mode: mode, status: 'Draft' })
      .then(refreshRequests)
      .catch((err) => toast.push({ type: 'error', message: `Your change is on this page but was not saved: ${errorText(err, 'unknown error')}` }))
  }

  // Profile completeness: how many of the 11 input fields have something in them.
  const completeness = Math.round(
    ([
      productName,
      description || scrapedUrls.length || uploadedFiles.length,
      details.productCategory, details.oneLiner, details.deploymentModel,
      details.primaryValueProp, details.pricingModel, details.currentCustomers,
      details.existingCompetitors, details.dealSizeAcv,
      (details.targetGeographies || []).length > 0 ? 'x' : '',
    ].filter(Boolean).length / 11) * 100,
  )

  const handleScrape = async () => {
    if (scraping || loading) return
    if (!websiteUrlInput.trim()) {
      setErrors((e) => ({ ...e, website: 'Enter a URL to scrape.' }))
      return
    }
    setScraping(true)
    setErrors((e) => ({ ...e, website: null }))
    try {
      const fd = new FormData()
      const url = normalizeWebsite(websiteUrlInput.trim())
      fd.append('urls', url)
      const result = await api.analyzeSource(fd)
      setScrapedUrls((prev) => [...prev, { url, summary: result?.one_liner || result?.primary_value_prop || '' }])
      if (result) {
        if (result.product_name && !productName) setProductName(result.product_name)
        setDetails((d) => ({
          ...d,
          productCategory: result.product_category || d.productCategory,
          oneLiner: result.one_liner || d.oneLiner,
          deploymentModel: result.deployment_model || d.deploymentModel,
          primaryValueProp: result.primary_value_prop || d.primaryValueProp,
          pricingModel: result.pricing_model || d.pricingModel,
          currentCustomers: result.current_customers || d.currentCustomers,
          existingCompetitors: result.existing_competitors || d.existingCompetitors,
          productDescription: result.product_description || result.one_liner || d.productDescription,
        }))
      }
      setWebsiteUrlInput('')
    } catch (err) {
      setErrors((e) => ({ ...e, website: errorText(err, 'Scraping failed.') }))
    } finally {
      setScraping(false)
    }
  }

  const handleGenerateIcp = async (e) => {
    e?.preventDefault?.()
    if (loading || scraping) return
    const pendingWebsite = websiteUrlInput.trim()
    const next = {}
    if (!productName.trim() && !description.trim() && !pendingWebsite && scrapedUrls.length === 0 && uploadedFiles.length === 0) {
      next.product = 'Enter a product name or a description.'
    }
    if (!leadsValid) next.numLeads = LEAD_COUNT_ERROR
    if (Object.keys(next).length) {
      setErrors(next)
      return
    }
    setErrors({})
    setLoading(true)
    try {
      let source = {}
      if (description.trim() || uploadedFiles.length > 0 || pendingWebsite) {
        const fd = new FormData()
        if (description.trim()) fd.append('description', description.trim())
        if (pendingWebsite) fd.append('urls', normalizeWebsite(pendingWebsite))
        uploadedFiles.forEach((f) => fd.append('files', f))
        source = await api.analyzeSource(fd)
      }
      const payload = buildIntake(source)
      const icp = await api.generateStructuredIcp(payload, requestId)
      setIcpDimensions(icp)
      setGeneratedIntake({ requestId, payload })

      if (requestId) {
        try {
          await saveDraft({ product_intake: payload, icp_dimensions: icp, status: 'Draft' })
          await refreshRequests()
        } catch (saveErr) {
          toast.push({ type: 'error', message: `The ICP was generated but the draft was not saved: ${errorText(saveErr, 'unknown error')}` })
        }
      }

      userOverrodeStep.current = false // Clear override since we just generated fresh ICP
      setStep(2)
      setConsistencyResult(null)
    } catch (err) {
      setErrors({ generate: errorText(err, 'ICP generation failed.') })
    } finally {
      setLoading(false)
    }
  }

  const handleVerifyConsistency = async () => {
    if (checkingConsistency) return
    setCheckingConsistency(true)
    setErrors({})
    try {
      const r = await api.checkIcpConsistency(icpDimensions)
      setConsistencyResult(r)

      // Update confidence and warnings per dimension based on the consistency result
      if (r && (r.consistent || (r.warnings && r.warnings.length > 0))) {
        const dimensionLabels = {
          firmographic: 'firmographic',
          technographic: 'technographic',
          team_structure: 'team structure & decision makers',
          buying_signals: 'buying signal',
          compliance: 'compliance',
          deployment_pref: 'deployment',
        }
        const updatedIcp = { ...icpDimensions }
        for (const key of DIMENSION_KEYS) {
          const val = updatedIcp[key]
          const isObj = typeof val === 'object' && val !== null
          const textVal = isObj ? val.value : val
          const related = r.consistent
            ? []
            : r.warnings.filter((w) => w.toLowerCase().includes(dimensionLabels[key]) || w.toLowerCase().includes(key.replace('_', ' ')))
          updatedIcp[key] = related.length
            ? { value: textVal || '', confidence: 'Low Confidence', warning: related[0] }
            : { value: textVal || '', confidence: isObj && !r.consistent ? val.confidence || 'High Confidence' : 'High Confidence', warning: null }
        }
        setIcpDimensions(updatedIcp)
        autoSaveIcp(updatedIcp)
      }
    } catch (err) {
      setErrors({ consistency: errorText(err, 'The consistency check failed.') })
    } finally {
      setCheckingConsistency(false)
    }
  }

  const handleLockAndLaunch = async () => {
    if (submitting) return
    setSubmitting(true)
    setErrors({})
    try {
      await pendingSave.current
      await api.createRequest({ research_mode: researchMode, product_intake: buildReviewedIntake(), icp_dimensions: launchCriteria, num_leads: leadsValid ? leadsCount : 10 }, requestId)
      await refreshRequests()
      setLaunched(true)
    } catch (err) {
      setErrors({ submit: errorText(err, 'Failed to launch the request.') })
    } finally {
      setSubmitting(false)
    }
  }

  const stepError = errors.generate || (step === 2 && (errors.product || errors.numLeads)) || ''
  const highConfidence = DIMENSION_KEYS.filter((k) => {
    const val = icpDimensions[k]
    if (typeof val === 'object' && val !== null && val.confidence) return val.confidence.toLowerCase().includes('high')
    return true // Default is high confidence until Verify consistency is run
  }).length

  return (
    <div className="flex h-full bg-app">
      <div className="flex min-w-0 flex-1 flex-col">
        <main ref={mainRef} className="flex-1 overflow-y-auto" onChangeCapture={() => { editedDraft.current = true }}>
          <div className="mx-auto max-w-3xl px-4 py-6 sm:px-6 sm:py-8">
            {launched ? (
              <div className="card flex flex-col items-center px-6 py-14 text-center shadow-lift">
                <span className="mb-4 flex h-16 w-16 items-center justify-center rounded-2xl bg-gradient-to-br from-emerald-500 to-teal-700 text-white shadow-lg shadow-emerald-600/30 ring-1 ring-white/30">
                  <CheckCircle2 aria-hidden="true" className="h-8 w-8" />
                </span>
                <h1 className="text-2xl font-black tracking-tight text-ink">Request launched</h1>
                <p className="mt-2 max-w-md text-sm text-muted">Quarry is finding companies that match your ICP. Open the list to follow its progress. You will be taken there in a few seconds.</p>
                <Button className="mt-5" onClick={() => navigate('/lead-requests')}>
                  View requests
                </Button>
              </div>
            ) : (
              <StepTransition stepKey={step}>
            {step === 1 ? (
              <form onSubmit={handleGenerateIcp} noValidate className="space-y-5">
                <p className="text-xs font-medium text-muted">Step 1 of 2</p>
                <PageHeader
                  className="mb-0"
                  title="Describe your product"
                  description="Quarry uses this to generate an Ideal Customer Profile (ICP) and find matching companies. The more detail you give, the closer the match."
                />

                <SearchKeyNotice state={searchKey} />
                {errors.generate && <InlineError>{errors.generate}</InlineError>}

                <div className="card space-y-5 p-5">
                  <Field
                    id="product-name"
                    label="Product name"
                    required
                    value={productName}
                    disabled={loading}
                    placeholder="e.g. Quarry"
                    hint="The name customers will see and search for."
                    error={errors.product}
                    onChange={(e) => {
                      setProductName(e.target.value)
                      if (errors.product) setErrors((x) => ({ ...x, product: null }))
                    }}
                  />
                </div>

                <SourceTabs
                  activeTab={activeTab}
                  onTabChange={setActiveTab}
                  description={description}
                  onDescriptionChange={(v) => {
                    setDescription(v)
                    if (errors.product) setErrors((x) => ({ ...x, product: null }))
                  }}
                  websiteUrlInput={websiteUrlInput}
                  onWebsiteUrlInputChange={setWebsiteUrlInput}
                  scrapedUrls={scrapedUrls}
                  onScrape={handleScrape}
                  scraping={scraping}
                  onRemoveUrl={(i) => setScrapedUrls((prev) => prev.filter((_, idx) => idx !== i))}
                  uploadedFiles={uploadedFiles}
                  onFilesChange={setUploadedFiles}
                  onRemoveFile={(i) => setUploadedFiles((prev) => prev.filter((_, idx) => idx !== i))}
                  errors={errors}
                  productName={productName}
                  productCategory={details.productCategory}
                  disabled={loading}
                />

                <AdditionalDetails values={details} onChange={setDetails} disabled={loading} />

                <div className="card p-5">
                  <Field
                    id="num-leads"
                    type="number"
                    inputMode="numeric"
                    min="1"
                    max={MAX_LEADS}
                    label="Number of leads"
                    value={numLeads}
                    disabled={loading}
                    hint={`How many companies to aim for, from 1 to ${MAX_LEADS}.`}
                    error={errors.numLeads}
                    onChange={(e) => {
                      setLeadCountOverride({ requestId, value: e.target.value })
                      if (errors.numLeads) setErrors((x) => ({ ...x, numLeads: null }))
                    }}
                  />
                </div>

              </form>
            ) : (
              <div className="space-y-5">
                <p className="text-xs font-medium text-muted">Step 2 of 2</p>
                <PageHeader
                  className="mb-0"
                  title="ICP definition"
                  description="Choose how far to research each company, then check the buyer profile and cost estimate."
                />

                <SearchKeyNotice state={searchKey} />
                {stepError && <InlineError>{stepError}</InlineError>}
                {errors.consistency && <InlineError>{errors.consistency}</InlineError>}
                {errors.submit && (
                  <InlineError>
                    {errors.submit}
                    {/Serper|search key/i.test(errors.submit) && (
                      <>
                        {' '}
                        <Link to="/profile" className="font-semibold underline">
                          Open Account settings
                        </Link>
                      </>
                    )}
                  </InlineError>
                )}

                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="secondary" loading={loading} disabled={busy && !loading} onClick={handleGenerateIcp}>
                    {!loading && <Sparkles aria-hidden="true" className="h-3.5 w-3.5" />}
                    Regenerate ICP
                  </Button>
                  <Button variant="secondary" loading={checkingConsistency} disabled={busy && !checkingConsistency} onClick={handleVerifyConsistency}>
                    {!checkingConsistency && <Sparkles aria-hidden="true" className="h-3.5 w-3.5" />}
                    Verify consistency
                  </Button>
                  <Button variant="secondary" loading={saving} disabled={busy && !saving} onClick={handleSaveDraft}>
                    {!saving && <Save aria-hidden="true" className="h-3.5 w-3.5" />}
                    Save draft
                  </Button>
                  <Button
                    variant="ghost"
                   
                    disabled={busy}
                    onClick={() => {
                      userOverrodeStep.current = true
                      setStep(1)
                    }}
                  >
                    <ArrowLeft aria-hidden="true" className="h-3.5 w-3.5" /> Modify inputs
                  </Button>
                </div>

                {consistencyResult && (
                  <div role="status" className={`flex items-start gap-3 rounded-md p-3 text-sm ${consistencyResult.consistent ? 'bg-ok-soft text-ok' : 'bg-warn-soft text-warn'}`}>
                    {consistencyResult.consistent ? <CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" /> : <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />}
                    <div className="min-w-0">
                      <p className="font-semibold">{consistencyResult.consistent ? 'No contradictions found' : 'Contradictions found'}</p>
                      {!consistencyResult.consistent && (
                        <ul className="mt-1 list-disc space-y-1 pl-4 text-xs">
                          {consistencyResult.warnings?.map((w, i) => (
                            <li key={i} className="break-words">{w}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                )}

                <ResearchMode value={researchMode} disabled={busy} onChange={(mode) => {
                  setResearchMode(mode)
                  autoSaveIcp(icpDimensions, mode)
                }} />

                <fieldset disabled={submitting} className="grid gap-3 rounded-lg border border-line bg-surface p-4 sm:grid-cols-2">
                  <legend className="px-1 text-sm font-semibold text-ink">Required company criteria</legend>
                  <p className="text-sm text-muted sm:col-span-2">Leave a field empty to treat that criterion as a preference.</p>
                  {[
                    ['required_location', 'Required company location'],
                    ['required_industry', 'Required company industry'],
                  ].map(([key, label]) => (
                    <Field key={key} label={label} value={icpDimensions[key] || ''} maxLength={160}
                      onChange={(event) => setIcpDimensions({ ...icpDimensions, [key]: event.target.value })}
                      onBlur={() => autoSaveIcp(icpDimensions)} />
                  ))}
                  <label className="flex flex-col gap-1 text-sm font-semibold text-ink sm:col-span-2">
                    Required business activity
                    <select className="h-11 rounded-lg border border-line bg-surface px-3 font-normal" value={icpDimensions.required_activity || ''}
                      onChange={(event) => {
                        const next = { ...icpDimensions, required_activity: event.target.value || null }
                        setIcpDimensions(next)
                        autoSaveIcp(next)
                      }}>
                      <option value="">Any activity</option>
                      <option value="manufacturer">Manufacturer</option>
                      <option value="supplier">Supplier</option>
                    </select>
                    <span className="text-xs font-normal text-muted">Companies without evidence for a required fact will need review.</span>
                  </label>
                  {researchMode !== 'quick' && <Field key={requestId} className="sm:col-span-2" label="Target buyer roles"
                    hint="Enter up to five titles separated by commas. Leave blank to use the buyer profile."
                    placeholder="Head of Procurement, Head of Purchasing"
                    defaultValue={icpDimensions.target_roles?.join(', ') || ''}
                    onChange={(event) => setIcpDimensions({ ...icpDimensions, target_roles: event.target.value.split(',').map((v) => v.trim()).filter(Boolean) })}
                    onBlur={() => autoSaveIcp(icpDimensions)} />}
                  {researchMode !== 'quick' && icpDimensions.target_roles?.length > 5 && <p role="alert" className="text-sm text-bad sm:col-span-2">Choose at most five target roles.</p>}
                  {[
                    ['search_country', 'Search country code', 'For example, IN or GB'],
                    ['search_language', 'Search language code', 'For example, en or hi'],
                  ].map(([key, label, hint]) => (
                    <Field key={key} label={label} hint={hint} value={icpDimensions[key] || ''} maxLength={2}
                      onChange={(event) => setIcpDimensions({ ...icpDimensions, [key]: event.target.value || null })}
                      onBlur={() => { if (validSearchLocale) autoSaveIcp(icpDimensions) }} />
                  ))}
                  {!validSearchLocale && <p role="alert" className="text-sm text-bad sm:col-span-2">Enter two letters for each search code you use.</p>}
                </fieldset>

                <LaunchCostPanel
                  researchMode={researchMode}
                  numLeads={leadsValid ? leadsCount : 10}
                  icpDimensions={icpDimensions}
                  sampleDisabled={!validSearchLocale || launchCriteria.target_roles?.length > 5}
                  buildPayload={() => ({ research_mode: researchMode, product_intake: buildReviewedIntake(), icp_dimensions: launchCriteria, num_leads: leadsValid ? leadsCount : 10 })}
                />

                <Reveal className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  {DIMENSION_KEYS.map((key) => (
                    <IcpCard
                      key={key}
                      dimensionKey={key}
                      value={icpDimensions[key]}
                      editing={editingCard === key}
                      draft={editDraft}
                      onChangeDraft={setEditDraft}
                      onStartEdit={(k) => {
                        setEditingCard(k)
                        const val = icpDimensions[k]
                        const isObj = typeof val === 'object' && val !== null
                        setEditDraft((isObj ? val.value : val) || '')
                      }}
                      onSave={(k) => {
                        const prevVal = icpDimensions[k]
                        const isObj = typeof prevVal === 'object' && prevVal !== null
                        const updated = {
                          value: editDraft,
                          confidence: isObj ? prevVal.confidence || 'High Confidence' : 'High Confidence',
                          warning: isObj ? prevVal.warning || null : null,
                        }
                        const newIcp = { ...icpDimensions, [k]: updated }
                        setIcpDimensions(newIcp)
                        setEditingCard(null)
                        setConsistencyResult(null)
                        autoSaveIcp(newIcp)
                      }}
                      onCancel={() => setEditingCard(null)}
                    />
                  ))}
                </Reveal>
              </div>
            )}
              </StepTransition>
            )}
          </div>
        </main>

        {!launched && (
          <footer className="shrink-0 border-t border-line bg-surface/80 px-4 py-3 shadow-lift backdrop-blur-xl sm:px-6">
            <div className="mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-3">
              {step === 1 ? (
                <div className="flex items-center gap-3">
                  <div role="progressbar" aria-label="Profile completeness" aria-valuemin={0} aria-valuemax={100} aria-valuenow={completeness} className="h-2 w-28 overflow-hidden rounded-full bg-head ring-1 ring-inset ring-line">
                    <div className="h-full rounded-full bg-gradient-to-r from-primary-500 to-accent-500 shadow-[0_0_10px_rgb(var(--p-500)/0.5)] transition-[width] duration-500" style={{ width: `${completeness}%` }} />
                  </div>
                  <span className="text-sm tabular-nums text-muted">{completeness}% filled in</span>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-3">
                  <span className="text-sm tabular-nums text-muted">{highConfidence} of 6 sections high confidence</span>
                </div>
              )}

              {step === 1 ? (
                <Button id="generate-icp-btn" loading={loading} disabled={scraping} onClick={handleGenerateIcp}>
                  {loading ? 'Generating ICP…' : 'Generate ICP'}
                  {!loading && <ArrowRight aria-hidden="true" className="h-4 w-4" />}
                </Button>
              ) : (
                <Button id="launch-request-btn" loading={submitting} disabled={!validSearchLocale || launchCriteria.target_roles?.length > 5 || (busy && !submitting)} onClick={handleLockAndLaunch}>
                  {submitting ? 'Launching…' : 'Find matching companies'}
                  {!submitting && <ArrowRight aria-hidden="true" className="h-4 w-4" />}
                </Button>
              )}
            </div>
          </footer>
        )}
      </div>

      <CommandPalette
        open={showCommandPalette}
        query={paletteSearch}
        onQuery={setPaletteSearch}
        requests={filteredRequests}
        onClose={() => setShowCommandPalette(false)}
        onPick={(r) => {
          setShowCommandPalette(false)
          setPaletteSearch('')
          const status = (r.status || 'pending').toLowerCase()
          navigate(status === 'pending' || status === 'active' ? `/request/${r.id || r._id}/intake` : `/request/${r.id || r._id}`)
        }}
      />
    </div>
  )
}
