import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ToastProvider } from '../components/kit'

vi.mock('../api', () => ({ api: { getLists: vi.fn().mockResolvedValue({ lists: [] }) } }))
vi.mock('../api.p3', () => ({
  outreachApi: {
    mailboxes: vi.fn(), sequences: vi.fn(), createMailbox: vi.fn(), testMailbox: vi.fn(), createSequence: vi.fn(),
    stats: vi.fn(), start: vi.fn(), pause: vi.fn(), enroll: vi.fn(), preview: vi.fn(), preflight: vi.fn(),
    resumeMailbox: vi.fn(), deleteMailbox: vi.fn(), pollMailbox: vi.fn(),
  },
}))

import { outreachApi } from '../api.p3'
import Outreach, { EnrollDialog } from './Outreach'

async function openDialog(user) {
  render(<ToastProvider><Outreach /></ToastProvider>)
  await user.click(screen.getByRole('tab', { name: 'Mailboxes' }))
  await user.click((await screen.findAllByRole('button', { name: 'Connect mailbox' }))[0])
  const dialog = await screen.findByRole('dialog')
  await user.type(within(dialog).getByLabelText(/Email address/), 'me@x.test')
  await user.type(within(dialog).getByLabelText(/SMTP host/), 'smtp.invalid')
  await user.type(within(dialog).getByLabelText(/SMTP password/), 'secret')
  return dialog
}

describe('Connect mailbox: test connection', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    outreachApi.mailboxes.mockResolvedValue({ mailboxes: [] })
    outreachApi.sequences.mockResolvedValue({ sequences: [] })
  })

  it('shows per-protocol results from the test', async () => {
    outreachApi.testMailbox.mockResolvedValue({
      ok: false, smtp: { ok: true, error: null }, imap: { ok: false, error: 'IMAP login was rejected' },
    })
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    await user.click(within(dialog).getByRole('button', { name: 'Test connection' }))
    const list = await within(dialog).findByRole('list', { name: 'Connection test results' })
    expect(list).toHaveTextContent('SMTP: connected')
    expect(list).toHaveTextContent('IMAP: failed')
    expect(list).toHaveTextContent('IMAP login was rejected')
    expect(outreachApi.testMailbox).toHaveBeenCalledWith(expect.objectContaining({ smtp_host: 'smtp.invalid' }))
  })

  it('shows a request failure as a failed SMTP result', async () => {
    outreachApi.testMailbox.mockRejectedValue(new Error('Network down'))
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    await user.click(within(dialog).getByRole('button', { name: 'Test connection' }))
    expect(await within(dialog).findByText('Network down')).toBeInTheDocument()
  })

  it('warns, without blocking, when the saved mailbox failed its test', async () => {
    outreachApi.createMailbox.mockResolvedValue({ _id: 'm1', warning: 'Saved, but the connection test failed. SMTP: timed out' })
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    await user.click(within(dialog).getByRole('button', { name: 'Connect' }))
    expect(await screen.findByText(/Saved, but the connection test failed/)).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('shows a failed inbox attempt, keeps the last success visible and can check again', async () => {
    const box = { _id: 'm1', email: 'me@x.test', imap_host: 'imap.x.test', daily_cap: 10,
      inbound_health: 'imap_check_failed', imap_last_success_at: '2026-01-04T09:00:00Z',
      imap_checked_at: '2026-01-04T09:05:00Z' }
    outreachApi.mailboxes.mockResolvedValue({ mailboxes: [box] })
    outreachApi.pollMailbox.mockImplementation(async () => {
      outreachApi.mailboxes.mockResolvedValue({ mailboxes: [{ ...box, inbound_health: null }] })
    })
    render(<ToastProvider><Outreach /></ToastProvider>)
    const user = userEvent.setup()
    await user.click(screen.getByRole('tab', { name: 'Mailboxes' }))
    expect(await screen.findByText('The latest inbox check failed.')).toBeInTheDocument()
    expect(screen.getByText(/Last successful inbox check/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check inbox' }))
    expect(outreachApi.pollMailbox).toHaveBeenCalledExactlyOnceWith('m1')
    expect(await screen.findByText(/Last successful inbox check/)).toBeInTheDocument()
    expect(screen.queryByText('The latest inbox check failed.')).not.toBeInTheDocument()
  })

  it('submits only eligible selected contacts and requires explicit address approval', async () => {
    outreachApi.enroll.mockResolvedValue({ enrolled: 1 })
    render(<ToastProvider><EnrollDialog open onClose={() => {}} sequences={[{ _id: 's1', name: 'Intro' }]}
      contacts={[{ decision_maker_id: 'd1', name: 'Dee Fox', email: 'dee@acme.test', email_type: 'work',
        email_status: 'verified', email_catch_all: false },
      { decision_maker_id: 'd2', name: 'Jane Doe', email: 'jane@acme.test', email_type: 'work', email_status: 'likely' }]}
    /></ToastProvider>)
    const user = userEvent.setup()
    const enroll = screen.getByRole('button', { name: 'Enroll' })
    expect(enroll).toBeDisabled()
    expect(screen.getByText('Mailbox verification required')).toBeInTheDocument()
    await user.click(screen.getByRole('checkbox', { name: /I approve the 1 eligible work address shown for Intro/ }))
    await user.click(enroll)
    expect(outreachApi.enroll).toHaveBeenCalledExactlyOnceWith('s1', {
      contacts: [{ decision_maker_id: 'd1' }], approvals: [{ decision_maker_id: 'd1', email: 'dee@acme.test' }], sequence_revision: 0,
    })
  })
})
