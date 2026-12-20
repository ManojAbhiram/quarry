import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { ToastProvider } from '../components/kit'

vi.mock('../api', () => ({
  api: {
    getSerperKey: vi.fn(),
    generateStructuredIcp: vi.fn(),
    updateLeadRequest: vi.fn(),
    checkIcpConsistency: vi.fn(),
    createRequest: vi.fn(),
    analyzeSource: vi.fn(),
    suggestChip: vi.fn(),
  },
}))
const leads = { requests: [], refreshRequests: vi.fn(() => Promise.resolve()) }
vi.mock('../context/LeadContext', () => ({ useLeads: () => leads }))

import { api } from '../api'
import NewRequest from './NewRequest'

const ICP = {
  firmographic: { value: 'Industry: B2B SaaS\nSize: 50-200', confidence: 'High Confidence', warning: null },
  technographic: 'Uses a CRM',
  team_structure: 'VP Sales',
  buying_signals: 'Hiring SDRs',
  compliance: 'SOC 2',
  deployment_pref: 'Cloud',
}
const DRAFT = {
  id: 'r1',
  title: 'Acme Lead Request',
  status: 'Draft',
  product_intake: { product_name: 'Acme', product_category: 'SaaS' },
  icp_dimensions: ICP,
}

function Where() {
  return <p data-testid="where">{useLocation().pathname}</p>
}

function editor() {
  return (
    <MemoryRouter initialEntries={['/request/r1/intake']}>
      <ToastProvider>
        <Routes>
          <Route path="/request/:id/intake" element={<NewRequest />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>
  )
}

function setup(requests = [{ id: 'r1', title: 'Acme Lead Request', status: 'Draft' }]) {
  leads.requests = requests
  return render(editor())
}

const generateButton = () => screen.getByRole('button', { name: /generate icp/i })

describe('NewRequest step 1', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    leads.refreshRequests = vi.fn(() => Promise.resolve())
    api.getSerperKey.mockResolvedValue({ has_key: true, masked: 'abcd' })
    api.updateLeadRequest.mockResolvedValue({})
  })

  it('asks for a product name or description inline and calls nothing when both are empty', async () => {
    setup([])
    await userEvent.click(generateButton())
    expect(screen.getByLabelText(/product name/i)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText(/enter a product name or a description/i)).toBeInTheDocument()
    expect(api.generateStructuredIcp).not.toHaveBeenCalled()
  })

  it('keeps a local intake edit when a saved draft arrives late', () => {
    const view = setup([])
    fireEvent.change(screen.getByLabelText(/product description/i), { target: { value: 'New field notes' } })
    leads.requests = [DRAFT]
    view.rerender(editor())
    expect(screen.getByLabelText(/product description/i)).toHaveValue('New field notes')
    expect(screen.getByText('Step 1 of 2')).toBeInTheDocument()
  })

  it.each(['0', '201', '1.5'])('rejects %s leads before asking the provider to generate an ICP', async (count) => {
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup([])
    await userEvent.type(screen.getByLabelText(/product name/i), 'Acme')
    const n = screen.getByLabelText(/number of leads/i)
    await userEvent.clear(n)
    await userEvent.type(n, count)
    await userEvent.click(generateButton())
    expect(api.generateStructuredIcp).not.toHaveBeenCalled()
    expect(screen.getByText(/between 1 and 200/i)).toBeInTheDocument()
  })

  it('generates the ICP for the maximum lead count and saves the draft', async () => {
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup([{ id: 'r1', title: 'Untitled', status: 'Draft' }])
    await userEvent.clear(screen.getByLabelText(/product name/i))
    await userEvent.type(screen.getByLabelText(/product name/i), 'Acme')
    const count = screen.getByLabelText(/number of leads/i)
    await userEvent.clear(count)
    await userEvent.type(count, '200')
    await userEvent.click(generateButton())
    expect(await screen.findByRole('heading', { name: /icp definition/i })).toBeInTheDocument()
    expect(api.generateStructuredIcp).toHaveBeenCalledWith(expect.objectContaining({ product_name: 'Acme', num_leads: 200 }), 'r1')
    expect(api.updateLeadRequest).toHaveBeenCalledWith('r1', expect.objectContaining({ status: 'Draft' }))
  })

  it('keeps the product description through generation and launch', async () => {
    const description = 'Dispatch software for commercial solar installers with regional field crews.'
    api.analyzeSource.mockResolvedValue({ product_category: 'Field service software' })
    api.generateStructuredIcp.mockResolvedValue(ICP)
    api.createRequest.mockResolvedValue({})
    setup()
    const user = userEvent.setup()
    await user.click(screen.getByLabelText(/product description/i))
    await user.paste(description)
    await user.click(generateButton())
    await screen.findByRole('heading', { name: /icp definition/i })
    const intake = api.generateStructuredIcp.mock.calls[0][0]
    expect(intake.product_description).toBe(description)
    await user.click(screen.getByRole('button', { name: /find matching companies/i }))
    expect(api.createRequest).toHaveBeenCalledWith(expect.objectContaining({ product_intake: intake }), 'r1')
  })

  it('does not fill in SaaS assumptions when describing a physical product', async () => {
    api.analyzeSource.mockResolvedValue({})
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup([])
    const description = 'We make reusable transit crates for warehouses and logistics companies in India.'
    fireEvent.change(screen.getByLabelText(/product description/i), { target: { value: description } })
    await userEvent.click(generateButton())
    expect(api.generateStructuredIcp).toHaveBeenCalledWith(expect.objectContaining({
      product_description: description,
      product_category: '',
      deployment_model: '',
      pricing_model: '',
      deal_size_acv: '',
    }), 'r1')
  })

  it('uses the website URL when generating directly from the Website tab', async () => {
    api.analyzeSource.mockResolvedValue({ product_description: 'Dispatch for solar installers' })
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup()
    expect(screen.getByText('Step 1 of 2')).toBeInTheDocument()
    expect(screen.queryByRole('complementary', { name: 'Request steps' })).toBeNull()
    await userEvent.click(screen.getByRole('tab', { name: 'Website' }))
    await userEvent.type(screen.getByLabelText('Website URL'), 'example.com')
    await userEvent.click(generateButton())
    await screen.findByRole('heading', { name: /icp definition/i })
    expect(screen.getByText('Step 2 of 2')).toBeInTheDocument()
    expect(api.analyzeSource).toHaveBeenCalledTimes(1)
    expect(api.analyzeSource.mock.calls[0][0].get('urls')).toBe('https://example.com')
    expect(api.generateStructuredIcp).toHaveBeenCalledWith(expect.objectContaining({
      product_description: 'Dispatch for solar installers',
    }), 'r1')
  })

  it('preserves explicit HTTP and the full page path when scraping a website', async () => {
    api.analyzeSource.mockResolvedValueOnce({ product_description: 'Dispatch software' })
    setup()
    await userEvent.click(screen.getByRole('tab', { name: 'Website' }))
    fireEvent.change(screen.getByLabelText('Website URL'), { target: { value: ' HTTP://www.example.com/Plans?q=A ' } })
    await userEvent.click(screen.getByRole('button', { name: 'Scrape' }))
    expect(api.analyzeSource.mock.calls[0][0].get('urls')).toBe('http://www.example.com/Plans?q=A')
  })

  it('rejects non-web URLs before scraping or generating', async () => {
    setup()
    await userEvent.click(screen.getByRole('tab', { name: 'Website' }))
    fireEvent.change(screen.getByLabelText('Website URL'), { target: { value: 'ftp://example.com' } })
    await userEvent.click(screen.getByRole('button', { name: 'Scrape' }))
    expect(screen.getByLabelText('Website URL')).toHaveAttribute('aria-invalid', 'true')
    await userEvent.click(generateButton())
    expect(api.analyzeSource).not.toHaveBeenCalled()
    expect(api.generateStructuredIcp).not.toHaveBeenCalled()
  })

  it('uses the edited description after the saved draft refreshes', async () => {
    api.analyzeSource.mockResolvedValue({ product_category: 'Field service software' })
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup()
    api.updateLeadRequest.mockImplementation(async (_id, draft) => {
      leads.requests = [{ ...leads.requests[0], ...draft }]
      return {}
    })
    const input = screen.getByLabelText(/product description/i)
    await userEvent.type(input, 'Original product details')
    await userEvent.click(generateButton())
    await screen.findByRole('heading', { name: /icp definition/i })
    await userEvent.click(screen.getByRole('button', { name: /modify inputs/i }))
    const editedInput = screen.getByLabelText(/product description/i)
    await userEvent.clear(editedInput)
    await userEvent.type(editedInput, 'Updated product details')
    await userEvent.click(generateButton())
    await screen.findByRole('heading', { name: /icp definition/i })
    expect(api.generateStructuredIcp).toHaveBeenLastCalledWith(expect.objectContaining({
      product_description: 'Updated product details',
    }), 'r1')
  })

  it('uses an uploaded document alongside a previously scraped website', async () => {
    api.analyzeSource
      .mockResolvedValueOnce({ product_description: 'Dispatch for solar installers' })
      .mockResolvedValueOnce({ product_description: 'Supports regional field crews' })
    api.generateStructuredIcp.mockResolvedValue(ICP)
    setup()
    await userEvent.click(screen.getByRole('tab', { name: 'Website' }))
    await userEvent.type(screen.getByLabelText('Website URL'), 'example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Scrape' }))
    await screen.findByText('https://example.com')
    await userEvent.click(screen.getByRole('tab', { name: 'Documents' }))
    const file = new File(['Supports regional field crews'], 'product.txt', { type: 'text/plain' })
    await userEvent.upload(screen.getByLabelText('Choose documents'), file)
    expect(screen.getByText(file.name)).toBeInTheDocument()
    await userEvent.click(generateButton())
    await screen.findByRole('heading', { name: /icp definition/i })
    expect(api.analyzeSource.mock.calls[1][0].getAll('files')).toEqual([file])
    const intake = api.generateStructuredIcp.mock.calls[0][0]
    expect(intake.product_description).toContain('Dispatch for solar installers')
    expect(intake.product_description).toContain('Supports regional field crews')
  })

  it('shows loading on the button and blocks a second click while generating', async () => {
    let finish
    api.generateStructuredIcp.mockReturnValue(new Promise((r) => (finish = r)))
    setup([])
    await userEvent.type(screen.getByLabelText(/product name/i), 'Acme')
    const button = generateButton()
    await userEvent.click(button)
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('aria-busy', 'true')
    await userEvent.click(button)
    expect(api.generateStructuredIcp).toHaveBeenCalledTimes(1)
    await act(async () => finish(ICP))
  })

  it('shows the error and stays on step 1 when generation fails', async () => {
    api.generateStructuredIcp.mockRejectedValue(Object.assign(new Error('Model is busy'), { status: 503 }))
    setup([])
    await userEvent.type(screen.getByLabelText(/product name/i), 'Acme')
    await userEvent.click(generateButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('Model is busy')
    expect(screen.getByRole('heading', { name: /describe your product/i })).toBeInTheDocument()
  })

  it('says the server could not be reached on a network error', async () => {
    api.generateStructuredIcp.mockRejectedValue(Object.assign(new Error('Failed to fetch'), { isNetworkError: true }))
    setup([])
    await userEvent.type(screen.getByLabelText(/product name/i), 'Acme')
    await userEvent.click(generateButton())
    expect(await screen.findByRole('alert')).toHaveTextContent(/couldn.t reach quarry/i)
  })
})

describe('NewRequest search key notice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    leads.refreshRequests = vi.fn(() => Promise.resolve())
  })

  it('tells the user up front, with a link to Account settings, when no key is set', async () => {
    api.getSerperKey.mockResolvedValue({ has_key: false, masked: null })
    setup([])
    const note = await screen.findByText(/no search key on your account/i)
    const link = within(note.closest('[role="status"]')).getByRole('link', { name: /account settings/i })
    expect(link).toHaveAttribute('href', '/profile')
  })

  it('shows nothing when a key is set', async () => {
    api.getSerperKey.mockResolvedValue({ has_key: true, masked: 'abcd' })
    setup([])
    await waitFor(() => expect(api.getSerperKey).toHaveBeenCalled())
    expect(screen.queryByText(/no search key/i)).not.toBeInTheDocument()
  })

  it('shows nothing, and invents nothing, when the lookup fails', async () => {
    api.getSerperKey.mockRejectedValue(new Error('down'))
    setup([])
    await waitFor(() => expect(api.getSerperKey).toHaveBeenCalled())
    expect(screen.queryByText(/no search key/i)).not.toBeInTheDocument()
  })
})

describe('NewRequest step 2', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    leads.refreshRequests = vi.fn(() => Promise.resolve())
    api.getSerperKey.mockResolvedValue({ has_key: true, masked: 'abcd' })
    api.updateLeadRequest.mockResolvedValue({})
  })

  const open = async () => {
    setup([DRAFT])
    await screen.findByRole('heading', { name: /icp definition/i })
  }

  it('opens straight on the ICP for a draft that already has one, with all six sections', async () => {
    await open()
    ;['Firmographics', 'Equipment & systems', 'Team & decision makers', 'Buying signals', 'Compliance needs', 'Delivery preferences'].forEach((n) => expect(screen.getByRole('region', { name: n })).toBeInTheDocument())
  })

  it('waits for pending autosaves and launches the selected depth and explicit criteria', async () => {
    const user = userEvent.setup()
    api.createRequest.mockResolvedValue({})
    let release
    api.updateLeadRequest.mockReturnValueOnce(new Promise((resolve) => { release = resolve }))
    await open()
    await user.click(screen.getByRole('radio', { name: 'Deep' }))
    await user.selectOptions(screen.getByLabelText(/required business activity/i), 'manufacturer')
    fireEvent.change(screen.getByLabelText(/target buyer roles/i), { target: { value: 'Head of Research and Development, CTO' } })
    await user.click(screen.getByRole('button', { name: /find matching companies/i }))
    expect(api.createRequest).not.toHaveBeenCalled()
    expect(api.updateLeadRequest).toHaveBeenCalledTimes(1)
    release({})
    await waitFor(() => expect(api.createRequest).toHaveBeenCalledWith(expect.objectContaining({
      research_mode: 'deep',
      icp_dimensions: expect.objectContaining({
        required_activity: 'manufacturer', target_roles: ['Head of Research and Development', 'CTO'],
      }),
    }), 'r1'))
  })

  it('saves the draft and confirms with a toast', async () => {
    await open()
    await userEvent.click(screen.getByRole('button', { name: /save draft/i }))
    await waitFor(() => expect(api.updateLeadRequest).toHaveBeenCalledWith('r1', expect.objectContaining({ status: 'Draft', icp_dimensions: ICP })))
    expect(await screen.findByRole('status')).toHaveTextContent(/draft saved/i)
  })

  it('keeps the saved lead count when launching a reopened draft', async () => {
    api.createRequest.mockResolvedValue({})
    setup([{ ...DRAFT, product_intake: { ...DRAFT.product_intake, num_leads: 1 } }])

    await userEvent.click(await screen.findByRole('button', { name: /find matching companies/i }))

    expect(api.createRequest).toHaveBeenCalledWith(expect.objectContaining({ num_leads: 1 }), 'r1')
  })

  it('shows an error toast when the draft cannot be saved', async () => {
    api.updateLeadRequest.mockRejectedValue(new Error('Disk full'))
    await open()
    await userEvent.click(screen.getByRole('button', { name: /save draft/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Disk full')
  })

  it('shows the consistency check error instead of swallowing it', async () => {
    api.checkIcpConsistency.mockRejectedValue(new Error('Checker offline'))
    await open()
    await userEvent.click(screen.getByRole('button', { name: /verify consistency/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Checker offline')
  })

  it('launches the search with the draft id, blocks a double click and shows the launched state', async () => {
    let finish
    api.createRequest.mockReturnValue(new Promise((r) => (finish = r)))
    await open()
    const launch = screen.getByRole('button', { name: /find matching companies/i })
    await userEvent.click(launch)
    expect(launch).toBeDisabled()
    await userEvent.click(launch)
    expect(api.createRequest).toHaveBeenCalledTimes(1)
    expect(api.createRequest).toHaveBeenCalledWith(expect.objectContaining({ icp_dimensions: ICP }), 'r1')
    await act(async () => finish({}))
    expect(await screen.findByRole('heading', { name: /request launched/i })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /view requests/i }))
    expect(screen.getByTestId('where')).toHaveTextContent('/lead-requests')
  })

  it('links to Account settings when the launch fails because the search key is missing', async () => {
    api.createRequest.mockRejectedValue(Object.assign(new Error('Add your Serper API key in Profile to launch lead generation.'), { status: 400 }))
    await open()
    await userEvent.click(screen.getByRole('button', { name: /find matching companies/i }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/serper api key/i)
    expect(within(alert).getByRole('link', { name: /account settings/i })).toHaveAttribute('href', '/profile')
  })

  it('goes back to the inputs with Modify inputs', async () => {
    await open()
    await userEvent.click(screen.getByRole('button', { name: /modify inputs/i }))
    expect(screen.getByRole('heading', { name: /describe your product/i })).toBeInTheDocument()
  })
})
