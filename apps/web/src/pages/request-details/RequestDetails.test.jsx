import { describe, it, expect, vi, beforeEach } from 'vitest'
import { cleanup, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const leadsContext = { requests: [], getResults: vi.fn(), refreshRequests: vi.fn(() => Promise.resolve()), globalSearchQuery: '' }
vi.mock('../../context/LeadContext', () => ({ useLeads: () => leadsContext }))
vi.mock('../../api', () => ({
  api: {
    post: vi.fn(() => Promise.resolve({ id: 'new-draft', status: 'Draft' })),
    findCompetitors: vi.fn(() => Promise.resolve({ results: [], status: 'completed' })),
    getDecisionMakers: vi.fn(() => Promise.resolve({ decision_makers: [] })),
    updateRequestLists: vi.fn(() => Promise.resolve()),
    getLists: vi.fn(() => Promise.resolve({ lists: [] })),
    exportCompanies: vi.fn(() => Promise.resolve()),
    analyzeIntent: vi.fn(),
    verifyAndSaveLeadEmail: vi.fn(),
  },
}))
vi.mock('../../api.p3', () => ({
  enrichApi: { keys: vi.fn().mockResolvedValue({ providers: [] }), findWorkEmail: vi.fn() },
  outreachApi: { sequences: vi.fn().mockResolvedValue({ sequences: [] }) },
}))

import { api } from '../../api'
import { enrichApi } from '../../api.p3'
import { ToastProvider } from '../../components/kit'
import RequestDetails from '../RequestDetails'

const makeLeads = (n) =>
  Array.from({ length: n }, (_, i) => ({
    _id: `id-${i}`,
    company_name: `Company ${String(i).padStart(3, '0')}`,
    industry: i % 2 ? 'Software' : 'Retail',
    match_score: String(100 - (i % 50)),
    contact_name: `Person ${i}`,
    contact_title: 'CEO',
    email: `p${i}@c${i}.example`,
    email_verified: true,
    email_confidence: i % 2 ? 'high' : 'medium',
    match_explanation: 'Short reason.',
  }))

function renderPage(request, leads, { keepMock = false } = {}) {
  leadsContext.requests = request ? [{ id: 'r1', title: 'Test run', business_type: 'Agencies', ...request }] : []
  if (!keepMock) leadsContext.getResults.mockResolvedValue({ leads, competitors: [], queries: [] })
  return render(
    <ToastProvider>
      <MemoryRouter initialEntries={['/request/r1']}>
        <Routes>
          <Route path="/request/:id" element={<RequestDetails />} />
          <Route path="/request/new-draft/intake" element={<p>Intake page</p>} />
          <Route path="/request/new-draft/companies" element={<p>Direct companies page</p>} />
        </Routes>
      </MemoryRouter>
    </ToastProvider>,
  )
}

describe('RequestDetails', () => {
  beforeEach(() => vi.clearAllMocks())

  it('starts with qualified companies and keeps unconfirmed rows available separately', async () => {
    const rows = makeLeads(2)
    rows[0].qualification_status = 'needs_review'
    rows[1].qualification_status = 'accepted'
    renderPage({ status: 'Completed' }, rows)
    const user = userEvent.setup()
    const table = within(await screen.findByRole('table'))
    expect(table.getByRole('checkbox', { name: 'Select Company 001' })).toBeInTheDocument()
    const strip = within(screen.getByRole('list', { name: 'Run summary' }))
    expect(strip.getByText('Qualified companies').closest('li')).toHaveTextContent('1')
    expect(table.queryByRole('checkbox', { name: 'Select Company 000' })).toBeNull()
    await user.click(screen.getByRole('tab', { name: /^All/ }))
    expect(table.getByRole('checkbox', { name: 'Select Company 000' })).toBeInTheDocument()
  })

  it('opens a company with a decision maker and explains skipped research for review rows', async () => {
    const rows = makeLeads(2)
    rows[0].qualification_status = 'needs_review'
    rows[1].qualification_status = 'accepted'
    api.getDecisionMakers.mockResolvedValueOnce({ decision_makers: [
      { id: 'person-2', lead_id: 'id-1', company_name: 'Company 001', name: 'Bo Two', title: 'CTO' },
    ] })
    renderPage({ status: 'Completed' }, rows)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('tab', { name: 'Decision makers' }))
    expect(await screen.findByText('Bo Two')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /^Company 000/ }))
    expect(screen.getByText(/Buyer lookup was skipped/)).toBeInTheDocument()
  })

  it('explains an interrupted lookup without reporting no matching contacts', async () => {
    const rows = makeLeads(1)
    rows[0].people_status = 'incomplete'
    renderPage({ status: 'Completed' }, rows)
    await userEvent.setup().click(await screen.findByRole('tab', { name: 'Decision makers' }))
    expect(await screen.findByText('Buyer lookup incomplete')).toBeInTheDocument()
  })

  it('shows how many decision makers were found when the lookup completed', async () => {
    const rows = [{ company_name: 'Mill', qualification_status: 'accepted', decision_makers: [] }]
    renderPage({ status: 'Completed', result_summary: {
      outcome: 'complete', accepted: 1, requested: 1, research_mode: 'standard',
      enrichment: { status: 'complete', completed: 1, total: 1, pending_stages: [] },
    } }, rows)
    expect(await screen.findByText(/No matching decision makers were confirmed/)).toBeInTheDocument()
  })

  it('keeps same-name reviews separate and sends only the approved company to export', async () => {
    const rows = makeLeads(2).map((l) => ({ ...l, company_name: 'Twin' }))
    renderPage({ status: 'Completed', saved_companies: ['id-1'] }, rows)
    const user = userEvent.setup()
    const table = within(await screen.findByRole('table'))
    await user.click(table.getAllByRole('checkbox', { name: 'Select Twin' })[1])
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(api.updateRequestLists).toHaveBeenCalledWith('r1', expect.objectContaining({
      saved_companies: ['id-1'], valid_leads: ['id-1'],
    })))
    api.exportCompanies.mockResolvedValueOnce({ exported: 1, omitted: 0 })
    await user.click(screen.getByRole('button', { name: 'Export' }))
    expect(screen.getByRole('combobox', { name: 'Companies to export' })).toHaveValue('approved')
    await user.click(screen.getByRole('button', { name: 'CSV (.csv)' }))
    expect(api.exportCompanies).toHaveBeenCalledWith('r1', 'csv', ['id-1'])
    expect(await screen.findByText(/Exported 1 company/)).toBeInTheDocument()
  }, 25000)

  it('keeps selections across views and announces hidden rows before a bulk action', async () => {
    renderPage({ status: 'Completed', saved_companies: ['id-1'] }, makeLeads(2))
    const user = userEvent.setup()
    const table = within(await screen.findByRole('table'))
    await user.click(table.getByRole('checkbox', { name: 'Select Company 000' }))
    await user.click(screen.getByRole('tab', { name: /^Saved/ }))
    expect(screen.getByText('Actions include 1 outside this view')).toBeInTheDocument()
    await user.click(table.getByRole('checkbox', { name: 'Select Company 001' }))
    await user.click(screen.getByRole('button', { name: 'Export' }))
    expect(screen.getByRole('combobox', { name: 'Companies to export' })).toHaveValue('selected')
    await user.click(screen.getByRole('button', { name: 'CSV (.csv)' }))
    expect(api.exportCompanies).toHaveBeenCalledWith('r1', 'csv', ['id-0', 'id-1'])
  }, 20000)

  it('shows company-only results without polling competitor or buyer endpoints', async () => {
    renderPage({ status: 'Completed', result_summary: {
      outcome: 'completed', requested: 1, accepted: 1, research_mode: 'quick',
      enrichment: { status: 'not_requested', total: 1, completed: 0, pending_stages: [] },
    } }, makeLeads(1))
    expect(await screen.findByText('Quick research')).toBeInTheDocument()
    expect(screen.getByText(/Buyer lookup was skipped/)).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Decision makers|Competitors/ })).toBeNull()
    expect(screen.queryByRole('columnheader', { name: 'Decision maker' })).toBeNull()
    expect(api.findCompetitors).not.toHaveBeenCalled()
    expect(api.getDecisionMakers).not.toHaveBeenCalled()
  })

  it('shows only contacts belonging to the selected company and asks before a fallback', async () => {
    api.getDecisionMakers.mockResolvedValueOnce({ decision_makers: [
      { id: 'person-1', lead_id: 'id-0', company_name: 'Twin', name: 'Ada One', title: 'CEO' },
      { id: 'person-2', lead_id: 'id-1', company_name: 'Twin', name: 'Bo Two', title: 'CEO' },
    ] })
    enrichApi.keys.mockResolvedValueOnce({ providers: [{ provider: 'hunter', byo_key: true }, { provider: 'pdl', byo_key: true }] })
    enrichApi.findWorkEmail.mockResolvedValueOnce({ results: [{ found: false, reason: 'no_match' }] })
    renderPage({ status: 'Completed' }, makeLeads(2).map((l) => ({ ...l, company_name: 'Twin' })))
    const user = userEvent.setup()
    await user.click(await screen.findByRole('tab', { name: 'Decision makers' }))
    expect(await screen.findByText('Ada One')).toBeInTheDocument()
    expect(screen.queryByText('Bo Two')).toBeNull()
    const fallback = await screen.findByRole('checkbox', { name: /Try People Data Labs/ })
    expect(fallback).not.toBeChecked()
    await user.click(fallback)
    await user.click(screen.getByRole('button', { name: 'Find work email for Ada One' }))
    expect(enrichApi.findWorkEmail).toHaveBeenCalledWith('id-0', 'person-1', true)
  }, 20000)

  it('runs a lookup for the selected contact and announces the row outcome', async () => {
    api.getDecisionMakers.mockResolvedValueOnce({ decision_makers: [
      { id: 'person-1', lead_id: 'id-0', company_name: 'Company 000', name: 'Dee Fox', title: 'CTO' },
      { id: 'person-2', lead_id: 'id-0', company_name: 'Company 000', name: 'Jane Doe', title: 'CEO' },
    ] })
    enrichApi.keys.mockResolvedValueOnce({ providers: [{ provider: 'hunter', byo_key: '…1234' }] })
    enrichApi.findWorkEmail.mockResolvedValueOnce({ results: [{ found: false, reason: 'unconfirmed_address' }] })
    renderPage({ status: 'Completed' }, makeLeads(1))
    const user = userEvent.setup()
    await user.click(await screen.findByRole('tab', { name: 'Decision makers' }))
    await user.click(await screen.findByRole('button', { name: 'Find work email for Dee Fox' }))
    expect(enrichApi.findWorkEmail).toHaveBeenCalledExactlyOnceWith('id-0', 'person-1')
    expect(await screen.findByText('The finder could not confirm a named work address.')).toHaveAttribute('role', 'status')
    expect(screen.getByRole('button', { name: 'Find work email for Jane Doe' })).toBeEnabled()
  })

  it('shows a loading state, then the companies with a text email status', async () => {
    renderPage({ status: 'Completed' }, makeLeads(3))
    expect(screen.getByRole('status', { name: 'Loading results' })).toBeInTheDocument()
    expect(await screen.findByRole('heading', { name: 'Test run', level: 1 })).toBeInTheDocument()
    const table = screen.getByRole('table')
    expect(within(table).getAllByText('Verified').length).toBeGreaterThan(0)
    expect(within(table).getAllByText('Likely').length).toBeGreaterThan(0)
  })

  it('shows an in-progress banner while the run is active', async () => {
    renderPage({ status: 'Active' }, [])
    expect(await screen.findByText('Run in progress')).toBeInTheDocument()
  })

  it('shows the failure reason and what to do next when a run failed with no leads', async () => {
    renderPage({ status: 'Failed', failure_reason: 'Your Serper key was rejected (401).' }, [])
    expect(await screen.findByText('Your Serper key was rejected (401).')).toBeInTheDocument()
    expect(screen.getByText(/start a new run/i)).toBeInTheDocument()
  })

  it('treats a failed run that kept leads as partial: banner plus the normal table', async () => {
    renderPage({ status: 'Failed', failure_reason: 'Search quota ran out.' }, makeLeads(6))
    expect(await screen.findByText('Run stopped early, 6 leads were kept')).toBeInTheDocument()
    expect(screen.getByText('Search quota ran out.')).toBeInTheDocument()
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  it('explains an empty completed run and offers a way back to edit', async () => {
    renderPage({ status: 'Completed' }, [])
    expect(await screen.findByText('No companies matched this profile')).toBeInTheDocument()
    await userEvent.click(screen.getAllByRole('button', { name: 'Edit request' })[1])
    expect(await screen.findByText('Intake page')).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/requests/r1/draft')
  })

  it('copies the original direct run only when Edit is clicked', async () => {
    renderPage({ status: 'Completed', request_type: 'direct_companies', research_mode: 'quick' }, makeLeads(1))
    const edit = await screen.findByRole('button', { name: 'Edit request' })
    expect(api.post).not.toHaveBeenCalled()
    await userEvent.click(edit)
    expect(await screen.findByText('Direct companies page')).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledExactlyOnceWith('/requests/r1/draft')
  })

  it('keeps the existing results open if draft creation fails', async () => {
    api.post.mockRejectedValueOnce(new Error('unavailable'))
    renderPage({ status: 'Completed' }, makeLeads(1))
    await userEvent.click(await screen.findByRole('button', { name: 'Edit request' }))
    expect(await screen.findByText(/Could not open a new draft/)).toBeInTheDocument()
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  it('counts qualified companies separately from companies in review and shows the stop reason', async () => {
    renderPage({ status: 'Completed', result_summary: {
      outcome: 'partial', requested: 25, accepted: 1, needs_review: 1, excluded: 0,
      reason_codes: ['budget_exhausted'],
    } }, makeLeads(2))
    expect(await screen.findByText('1 of 25 companies qualified')).toBeInTheDocument()
    expect(screen.getByText(/run reached its provider budget/i)).toBeInTheDocument()
    expect(screen.getByText(/1 company needs review/i)).toBeInTheDocument()
  })

  it('pages a large run 25 at a time with the total visible, and search covers all rows', async () => {
    renderPage({ status: 'Completed' }, makeLeads(120))
    await screen.findByRole('table')
    expect(screen.getAllByRole('row')).toHaveLength(26) // header + 25
    expect(screen.getByText(/Showing/)).toHaveTextContent('Showing 25 of 120 companies')

    await userEvent.click(screen.getByRole('button', { name: 'Show 25 more' }))
    expect(screen.getAllByRole('row')).toHaveLength(51)

    await userEvent.type(screen.getByRole('searchbox', { name: /search companies/i }), 'Company 119')
    expect(screen.getByText(/Showing/)).toHaveTextContent('Showing 1 of 1 companies')
  }, 40000)

  it('opens a lead with a click and closes it with Escape', async () => {
    renderPage({ status: 'Completed' }, makeLeads(3))
    await userEvent.click((await screen.findAllByRole('button', { name: 'Company 000' }))[0])
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('shows an error with a retry when the results cannot be loaded', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    renderPage({ status: 'Completed' }, [])
    leadsContext.getResults.mockReset()
    leadsContext.getResults.mockRejectedValue(Object.assign(new Error('x'), { isNetworkError: true }))
    cleanup()
    renderPage({ status: 'Completed' }, [], { keepMock: true })
    expect(await screen.findByRole('alert')).toHaveTextContent(/can't reach quarry/i)
    leadsContext.getResults.mockResolvedValue({ leads: [], competitors: [], queries: [] })
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('heading', { name: 'Test run', level: 1 })).toBeInTheDocument()
  })

  it('shows a stat strip with companies, contacts and the average match', async () => {
    const leads = [
      { company_name: 'A Co', match_score: '90', contact_name: 'Ann' },
      { company_name: 'B Co', match_score: '70' },
    ]
    renderPage({ status: 'Completed' }, leads)
    const strip = await screen.findByRole('list', { name: 'Run summary' })
    expect(within(strip).getByText('Companies').closest('li')).toHaveTextContent('2')
    expect(within(strip).getByText('Contacts').closest('li')).toHaveTextContent('1')
    expect(within(strip).getByText('Average match').closest('li')).toHaveTextContent('80')
  })

  it('shows a dash instead of an average when no company has a match score', async () => {
    renderPage({ status: 'Completed' }, [{ company_name: 'A Co' }])
    const strip = await screen.findByRole('list', { name: 'Run summary' })
    expect(within(strip).getByText('Average match').closest('li')).not.toHaveTextContent(/\d/)
  })

  it('marks the selected results tab and keeps rows identifiable for animation', async () => {
    renderPage({ status: 'Completed' }, makeLeads(3))
    await screen.findByRole('table')
    expect(screen.getByRole('tab', { name: /^Companies/ })).toHaveAttribute('aria-selected', 'true')
    expect(document.querySelectorAll('[data-flip-id]')).toHaveLength(3)
  })

  it('returns focus to the row that opened the lead panel', async () => {
    renderPage({ status: 'Completed' }, makeLeads(3))
    const opener = (await screen.findAllByRole('button', { name: 'Company 000' }))[1]
    opener.focus()
    await userEvent.click(opener)
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(opener).toHaveFocus())
  })
})
