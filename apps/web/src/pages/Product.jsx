import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import * as Tabs from '@radix-ui/react-tabs'
import { ArrowDown, ArrowRight, ArrowUpRight, Bell, Building2, Check, ClipboardList, Mail, Search } from 'lucide-react'
import BrandLogo from '../components/BrandLogo'
import PaletteSwitcher from '../components/PaletteSwitcher'
import ThemeSwitcher from '../components/ThemeSwitcher'
import { Field } from '../components/kit'
import { api } from '../api'
import ProductDemo from './ProductDemo'
import './Product.css'

const FLOWS = [
  {
    id: 'discover',
    label: 'Find new companies',
    title: 'Start with your ideal customer',
    text: 'Describe what you sell and who it helps. Refine the company size, markets, and buyer roles you want Quarry to research.',
    steps: ['Describe your product or service', 'Review your customer profile', 'Preview and launch research'],
    example: 'We manufacture reusable transit crates. Find Indian logistics companies with distribution sites and look for operations or procurement leaders.',
  },
  {
    id: 'list',
    label: 'Research my list',
    title: 'Start with companies you know',
    text: 'Enter company names or import a CSV. Choose the roles you want to research, then review the companies and decision-makers Quarry finds.',
    steps: ['Enter companies or import a CSV', 'Choose the roles to research', 'Review and save your results'],
    example: 'A facility maintenance firm imports its Bengaluru trade fair list and finds facilities managers to follow up with.',
  },
]

const USE_CASES = [
  { icon: Search, title: 'Qualify accounts', description: 'Review why a company matches your criteria and inspect its sources. Set aside companies that need more evidence.' },
  { icon: ClipboardList, title: 'Build a shortlist', description: 'Keep relevant companies and decision-makers together. Export the list or hand it off to your CRM.' },
  { icon: Bell, title: 'Time your follow-up', description: 'Review contacts before starting outreach and watch target accounts for changes worth following up on.' },
]

function Suggestions() {
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState(false)
  const [error, setError] = useState('')
  const busy = useRef(false)

  async function submit(event) {
    event.preventDefault()
    if (busy.current) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const suggestion = Object.fromEntries(['name', 'email', 'message'].map((key) => [key, fields.get(key).trim()]))
    if (Object.values(suggestion).some((value) => !value)) {
      setError('Fill in your name, email, and suggestion.')
      return
    }
    busy.current = true
    setSending(true)
    setSent(false)
    setError('')
    try {
      await api.sendProductSuggestion(suggestion)
      form.reset()
      setSent(true)
    } catch (err) {
      setError(err.status === 429
        ? 'Too many suggestions. Please try again later.'
        : 'We couldn’t send your suggestion. Please try again.')
    } finally {
      busy.current = false
      setSending(false)
    }
  }

  return (
    <section id="suggestions" className="product-section product-suggestions" aria-labelledby="suggestion-title">
      <div className="product-suggestion-intro">
        <span className="product-feature-icon"><Mail size={22} aria-hidden="true" /></span>
        <h2 id="suggestion-title">What would make Quarry better for you?</h2>
        <p>Tell us what you’d add or change. We’ll use your email to follow up if we have a question.</p>
      </div>
      <form onSubmit={submit} className="product-form">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" name="name" autoComplete="name" required maxLength={100} />
          <Field label="Email" name="email" type="email" autoComplete="email" required maxLength={254} />
        </div>
        <Field label="Suggestion" name="message" as="textarea" rows={4} required maxLength={3000} />
        <div className="product-form-actions">
          <button className="product-button" type="submit" disabled={sending}>
            {sending ? 'Sending…' : 'Send suggestion'} <ArrowUpRight size={16} aria-hidden="true" />
          </button>
          {sent && <p role="status" className="product-form-success"><Check size={16} aria-hidden="true" /> Suggestion sent. Thank you.</p>}
          {error && <p role="alert" className="text-sm text-bad">{error}</p>}
        </div>
      </form>
    </section>
  )
}

export default function Product() {
  return (
    <div className="product-page">
      <header className="product-header">
        <div className="product-shell product-nav">
          <Link to="/" className="product-brand">
            <BrandLogo title="" className="h-7 w-7" /> Quarry
          </Link>
          <nav aria-label="Product" className="product-nav-sections">
            <a href="#product-demo">Product demo</a>
            <a href="#how-it-works">How it works</a>
            <a href="#use-cases">Use cases</a>
            <a href="#suggestions">Suggestions</a>
          </nav>
          <div className="product-nav-account">
            <div className="product-nav-appearance">
              <PaletteSwitcher />
              <ThemeSwitcher />
            </div>
            <Link to="/login">Sign in</Link>
            <Link to="/register" className="product-nav-create">Create account <ArrowUpRight size={14} aria-hidden="true" /></Link>
          </div>
        </div>
      </header>

      <main id="main-content">
        <div className="product-stage">
          <section className="product-hero" aria-labelledby="product-title">
            {/* Patryk Jasiński on Unsplash. https://unsplash.com/photos/BQSsGu0he24 */}
            <picture className="product-hero-photo">
              <source media="(max-width: 640px)" srcSet="/quarry-port-small.webp" />
              <img src="/quarry-port.webp" alt="" />
            </picture>
            <div className="product-shell product-hero-content">
              <p className="product-hero-category"><span aria-hidden="true" /> B2B prospecting</p>
              <h1 id="product-title">Find the right companies. <span>Know who to contact.</span></h1>
              <p className="product-hero-summary">Find business buyers for physical products, services, or software. See why an account fits and who to contact.</p>
              <div className="product-hero-actions">
                <Link to="/register" className="product-button">Get started <ArrowRight size={17} aria-hidden="true" /></Link>
                <a href="#product-demo" className="product-secondary">Try a sample run <ArrowDown size={16} aria-hidden="true" /></a>
              </div>
            </div>
          </section>
          <div className="product-shell product-demo-wrap">
            <ProductDemo />
          </div>
        </div>

        <div className="product-shell">
          <section id="how-it-works" className="product-section product-workflow-section" aria-labelledby="workflow-title">
            <div>
              <h2 id="workflow-title">Two ways to start your research</h2>
              <p>Start from a customer profile or bring the companies you already want to reach.</p>
            </div>
            <Tabs.Root defaultValue={FLOWS[0].id} className="product-workflow">
              <Tabs.List aria-label="Research starting point" className="product-tabs">
                {FLOWS.map((flow) => <Tabs.Trigger key={flow.id} value={flow.id}>{flow.label}</Tabs.Trigger>)}
              </Tabs.List>
              {FLOWS.map(({ id, title, text, steps, example }) => (
                <Tabs.Content key={id} value={id} className="product-flow">
                  <div>
                    <h3>{title}</h3>
                    <p>{text}</p>
                    <ol>{steps.map((step) => <li key={step}>{step}</li>)}</ol>
                  </div>
                  <aside className="product-example">
                    <Building2 size={19} aria-hidden="true" />
                    <h4>Example brief</h4>
                    <p>{example}</p>
                  </aside>
                </Tabs.Content>
              ))}
            </Tabs.Root>
          </section>

          <section id="use-cases" className="product-section" aria-labelledby="use-cases-title">
            <h2 id="use-cases-title">Turn your research into a next step</h2>
            <ul className="product-use-cases">
              {USE_CASES.map(({ icon: Icon, title, description }) => (
                <li key={title}>
                  <span className="product-feature-icon"><Icon size={21} aria-hidden="true" /></span>
                  <h3>{title}</h3>
                  <p>{description}</p>
                </li>
              ))}
            </ul>
            <div className="product-start">
              <p>Ready to research your own prospects?</p>
              <Link to="/register" className="product-button">Start your research <ArrowRight size={17} aria-hidden="true" /></Link>
            </div>
          </section>

          <Suggestions />
        </div>
      </main>

      <footer className="product-footer">
        <div className="product-shell">
          <Link to="/" className="product-brand"><BrandLogo title="" className="h-6 w-6" /> Quarry</Link>
          <Link to="/privacy">Privacy</Link>
        </div>
      </footer>
    </div>
  )
}
