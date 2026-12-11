import { useState } from 'react'
import * as Tabs from '@radix-ui/react-tabs'
import { ArrowRight, Bookmark, Building2, Check, ChevronRight, FileText, FolderOpen, Search, Users } from 'lucide-react'
import BrandLogo from '../components/BrandLogo'

const ACCOUNTS = [
  {
    id: 'asterline',
    name: 'Asterline Logistics',
    location: 'Mumbai, Maharashtra',
    specialty: 'Logistics services',
    qualified: true,
    source: 'Company careers page',
    evidence: 'Hiring a regional operations manager to support a new distribution centre near Bhiwandi.',
    person: 'Priya Nair',
    role: 'Head of Operations',
    contactSource: 'Company leadership page',
  },
  {
    id: 'indus',
    name: 'Indus Grove Distribution',
    location: 'Ahmedabad, Gujarat',
    specialty: 'Distribution',
    qualified: true,
    source: 'Company services page',
    evidence: 'Operates four regional sites, with centralized warehouse and transport planning.',
    person: 'Arjun Mehta',
    role: 'Director of Supply Chain',
    contactSource: 'Company news page',
  },
  {
    id: 'malabar',
    name: 'Malabar Route Freight',
    location: 'Kochi, Kerala',
    specialty: 'Road freight',
    qualified: false,
    source: 'Company about page',
    evidence: 'Lists regional freight services. Team size and hiring plans still need confirmation.',
    person: 'Kavya Iyer',
    role: 'Operations Manager',
    contactSource: 'Company team page',
  },
]

export default function ProductDemo() {
  const [activeId, setActiveId] = useState(ACCOUNTS[0].id)
  const [tab, setTab] = useState('companies')
  const [shortlist, setShortlist] = useState([])
  const account = ACCOUNTS.find(({ id }) => id === activeId)
  const saved = shortlist.includes(activeId)
  const savedAccounts = ACCOUNTS.filter(({ id }) => shortlist.includes(id))

  function toggleSave(id) {
    setShortlist((current) => current.includes(id)
      ? current.filter((item) => item !== id)
      : [...current, id])
  }

  return (
    <section id="product-demo" className="product-demo" aria-label="Interactive Quarry demo">
      <header className="product-demo-top">
        <div className="product-demo-path">
          <BrandLogo title="" className="h-5 w-5" />
          <span>Research</span>
          <ChevronRight size={14} aria-hidden="true" />
          <strong>Reusable transit crate buyers in India</strong>
        </div>
        <span className="product-demo-sample">Sample workspace</span>
      </header>
      <Tabs.Root value={tab} onValueChange={setTab}>
        <Tabs.List className="product-demo-tabs" aria-label="Sample research stages">
          <Tabs.Trigger value="companies"><Building2 size={16} aria-hidden="true" /> Companies</Tabs.Trigger>
          <Tabs.Trigger value="people"><Users size={16} aria-hidden="true" /> Decision-makers</Tabs.Trigger>
          <Tabs.Trigger value="shortlist">
            <Bookmark size={16} aria-hidden="true" /> Shortlist <span className="product-demo-count">{shortlist.length}</span>
          </Tabs.Trigger>
        </Tabs.List>
        <Tabs.Content value="companies" className="product-demo-split">
          <div className="product-demo-results">
            <div className="product-demo-filter">
              <Search size={15} aria-hidden="true" />
              <span>India</span><span>Logistics &amp; distribution</span>
            </div>
            <div className="product-demo-table-head"><span>Company</span><span>Fit</span></div>
            <ul className="product-demo-company-list">
              {ACCOUNTS.map((item) => (
                <li key={item.id}>
                  <button type="button" aria-pressed={activeId === item.id} onClick={() => setActiveId(item.id)}>
                    <span className="product-demo-letter" aria-hidden="true">{item.name[0]}</span>
                    <span className="product-demo-company">
                      <strong>{item.name}</strong>
                      <span>{item.location} · {item.specialty}</span>
                    </span>
                    <span className={item.qualified ? 'product-fit' : 'product-review'}>
                      {item.qualified ? 'Good fit' : 'Needs review'}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
          <aside className="product-demo-details">
            <p className="product-demo-caption">Company evidence</p>
            <h2>{account.name}</h2>
            <div className="product-demo-evidence">
              <FileText size={17} aria-hidden="true" />
              <div><strong>{account.source}</strong><p>{account.evidence}</p></div>
            </div>
            <button type="button" className="product-demo-action" onClick={() => setTab('people')}>
              View decision-maker <ArrowRight size={15} aria-hidden="true" />
            </button>
          </aside>
        </Tabs.Content>
        <Tabs.Content value="people" className="product-demo-split">
          <div className="product-demo-results product-demo-person">
            <p className="product-demo-caption">{account.name}</p>
            <h2>{account.person}</h2>
            <p>{account.role}</p>
            <button type="button" className="product-demo-action" onClick={() => setTab('companies')}>
              Back to companies
            </button>
          </div>
          <aside className="product-demo-details">
            <p className="product-demo-caption">Role evidence</p>
            <div className="product-demo-evidence">
              <FileText size={17} aria-hidden="true" />
              <div><strong>{account.contactSource}</strong><p>{account.role} at {account.name}</p></div>
            </div>
            <button type="button" className="product-demo-action" aria-pressed={saved} onClick={() => toggleSave(activeId)}>
              {saved ? <Check size={16} aria-hidden="true" /> : <Bookmark size={16} aria-hidden="true" />}
              {saved ? 'Saved to shortlist' : 'Save to shortlist'}
            </button>
          </aside>
        </Tabs.Content>
        <Tabs.Content value="shortlist" className="product-demo-shortlist">
          {savedAccounts.length > 0 ? (
            <ul>
              {savedAccounts.map((item) => (
                <li key={item.id}>
                  <div><strong>{item.name}</strong><p>{item.person} · {item.role}</p></div>
                  <button type="button" className="product-demo-action" aria-label={`Remove ${item.name}`} onClick={() => toggleSave(item.id)}>
                    Remove
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <div className="product-demo-empty">
              <FolderOpen size={24} aria-hidden="true" />
              <h2>Your sample shortlist is empty.</h2>
              <p>Explore a company and save a decision-maker to see them here.</p>
              <button type="button" className="product-demo-action" onClick={() => setTab('companies')}>Browse companies</button>
            </div>
          )}
        </Tabs.Content>
      </Tabs.Root>
    </section>
  )
}
