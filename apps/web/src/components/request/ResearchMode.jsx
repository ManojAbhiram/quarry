import { Building2, Users, Layers } from 'lucide-react'

export default function ResearchMode({ value, onChange, direct = false, disabled = false }) {
  const choices = [
    ['quick', Building2, 'Quick', direct ? 'Check company identities only.' : 'Check companies against your requirements.'],
    ['standard', Users, 'Standard', 'Add current buyers in your target roles.'],
    ['deep', Layers, 'Deep', direct ? 'Include buyer activity and company profiles.' : 'Add activity, technology, market signals and competitors.'],
  ]
  return (
    <fieldset disabled={disabled} className="min-w-0">
      <legend className="mb-1 text-base font-bold tracking-tight text-ink">Research depth</legend>
      <p className="mb-3 text-sm text-muted">Choose what to look up. Extra research can take longer and use more credits.</p>
      <div className="grid gap-2 sm:grid-cols-3">
        {choices.map(([key, Icon, title, hint]) => (
          <label key={key} className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3.5 transition-colors focus-within:ring-2 focus-within:ring-primary-500 sm:flex-col ${value === key
            ? 'border-primary-600 bg-primary-50 dark:border-primary-400 dark:bg-primary-950/50'
            : 'border-line bg-surface hover:bg-head'}`}>
            <span className="flex shrink-0 items-center gap-2 sm:w-full sm:justify-between">
              <Icon className="hidden h-5 w-5 text-primary-700 sm:block dark:text-primary-300" aria-hidden="true" />
              <input type="radio" name="research-depth" value={key} checked={value === key} aria-label={title}
                className="mt-1 h-4 w-4 accent-primary-600 sm:mt-0" onChange={() => onChange(key)} />
            </span>
            <span><strong className="block text-sm text-ink">{title}</strong>
              <span className="mt-0.5 block text-xs leading-5 text-muted">{hint}</span></span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}
