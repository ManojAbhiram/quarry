import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

vi.mock('./api', async (importOriginal) => ({
  ...(await importOriginal()),
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    sendProductSuggestion: vi.fn(),
    logout: vi.fn(() => Promise.resolve()),
  },
}))

import { api } from './api'
import App from './App'

const networkError = () => Object.assign(new Error('Failed to fetch'), { isNetworkError: true })

describe('App routing and boot', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.history.pushState({}, '', '/')
  })

  it('shows a 404 page for an unknown URL instead of silently redirecting', async () => {
    window.history.pushState({}, '', '/this-does-not-exist')
    render(<App />)
    expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
  })

  it('shows a labelled loading state while the saved session is being checked', async () => {
    localStorage.setItem('session', '1')
    api.get.mockReturnValue(new Promise(() => {})) // never answers
    render(<App />)
    expect(await screen.findByRole('status')).toHaveTextContent('Loading')
  })

  it('shows an error with a retry when the server cannot be reached, and keeps the user signed in', async () => {
    localStorage.setItem('session', '1')
    api.get.mockRejectedValueOnce(networkError())
    render(<App />)
    expect(await screen.findByRole('alert')).toHaveTextContent("Can't reach Quarry")
    expect(localStorage.getItem('session')).toBe('1')

    api.get.mockImplementation((path) => Promise.resolve(path === '/users/me' ? { name: 'Asha', email: 'a@b.co' } : []))
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByText("Can't reach Quarry")).not.toBeInTheDocument())
    expect(api.get.mock.calls.filter(([path]) => path === '/users/me')).toHaveLength(2) // the retry asked the server again
  })

  it('shows the public product page and links to both account flows', async () => {
    render(<App />)
    expect(await screen.findByRole('heading', { level: 1, name: /find the right companies/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Get started' })).toHaveAttribute('href', '/register')
    await userEvent.click(screen.getByRole('tab', { name: 'Research my list' }))
    expect(screen.getByRole('heading', { name: 'Start with companies you know' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'Sign in' }))
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
  })

  it('sends a suggestion from the public product page without an account', async () => {
    api.sendProductSuggestion.mockResolvedValueOnce({})
    render(<App />)
    await userEvent.type(await screen.findByRole('textbox', { name: 'Name' }), 'Quarry Visitor')
    await userEvent.type(screen.getByRole('textbox', { name: 'Email' }), 'visitor@example.com')
    await userEvent.type(screen.getByRole('textbox', { name: 'Suggestion' }), 'Add a filter for team size.')
    await userEvent.click(screen.getByRole('button', { name: 'Send suggestion' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Suggestion sent')
    expect(api.sendProductSuggestion).toHaveBeenCalledWith({
      name: 'Quarry Visitor',
      email: 'visitor@example.com',
      message: 'Add a filter for team size.',
    })
  })

  it('lets a visitor inspect a sample account and save it to the sample shortlist', async () => {
    render(<App />)
    await userEvent.click(screen.getByRole('button', { name: /Indus Grove Distribution/ }))
    expect(screen.getByRole('heading', { name: 'Indus Grove Distribution' })).toBeInTheDocument()
    expect(screen.getByText(/four regional sites/i)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'View decision-maker' }))
    expect(screen.getByRole('heading', { name: 'Arjun Mehta' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save to shortlist' }))
    await userEvent.click(screen.getByRole('tab', { name: /Shortlist/ }))
    expect(screen.getByRole('tabpanel', { name: /Shortlist/ })).toHaveTextContent('Indus Grove Distribution')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Indus Grove Distribution' }))
    expect(screen.getByText('Your sample shortlist is empty.')).toBeInTheDocument()
  })

  it('shares the selected appearance and palette between the product and login pages', async () => {
    render(<App />)
    await userEvent.click(screen.getByRole('button', { name: 'Appearance' }))
    expect(screen.getByRole('menuitemradio', { name: /System/ })).toHaveAttribute('aria-checked', 'true')
    await userEvent.click(screen.getByRole('menuitemradio', { name: 'Dark' }))
    expect(document.documentElement).toHaveClass('dark')
    await userEvent.click(screen.getByRole('button', { name: 'Colour palette' }))
    await userEvent.click(screen.getByRole('menuitemradio', { name: /Midnight/ }))
    await userEvent.click(screen.getByRole('link', { name: 'Sign in' }))
    expect(document.documentElement.dataset.palette).toBe('midnight')
    await userEvent.click(screen.getByRole('button', { name: 'Appearance' }))
    expect(screen.getByRole('menuitemradio', { name: 'Dark' })).toHaveAttribute('aria-checked', 'true')
    await userEvent.click(screen.getByRole('menuitemradio', { name: /System/ }))
    expect(localStorage.getItem('theme')).toBeNull()
  })
})
