import { useEffect, useRef } from 'react'
import { Check } from 'lucide-react'
import { Menu } from './kit'

const control = 'header-control flex h-9 w-9 items-center justify-center rounded-xl border border-line bg-surface/80 text-muted shadow-sm hover:bg-surface hover:text-ink'

function Options({ label, options, value, select }) {
  const ref = useRef(null)

  useEffect(() => {
    const selected = ref.current?.querySelector('[aria-checked="true"]') ?? ref.current?.querySelector('[role="menuitemradio"]')
    selected?.focus()
  }, [])

  function onKeyDown(event) {
    const items = Array.from(ref.current.querySelectorAll('[role="menuitemradio"]'))
    const index = items.indexOf(document.activeElement)
    const offsets = { ArrowDown: 1, ArrowUp: -1 }
    let next
    if (event.key in offsets) next = (index + offsets[event.key] + items.length) % items.length
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = items.length - 1
    else return
    event.preventDefault()
    items[next]?.focus()
  }

  return (
    <div ref={ref} role="menu" aria-label={label} onKeyDown={onKeyDown}>
      <p aria-hidden="true" className="px-3 pb-1 pt-1.5 text-xs font-semibold text-muted">{label}</p>
      {options.map(({ id, name, description, visual }) => (
        <button
          key={id}
          type="button"
          role="menuitemradio"
          aria-checked={id === value}
          onClick={() => select(id)}
          className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm text-ink ${id === value ? 'bg-primary-50 dark:bg-primary-950/60' : 'hover:bg-head'}`}
        >
          {visual}
          <span className="min-w-0 flex-1">
            <span className="block font-semibold">{name}</span>
            {description && <span className="block text-xs text-muted">{description}</span>}
          </span>
          {id === value && <Check aria-hidden="true" className="h-4 w-4 shrink-0 text-primary-700 dark:text-primary-300" />}
        </button>
      ))}
    </div>
  )
}

export default function AppearanceMenu({ label, icon: Icon, options, value, onChange, align }) {
  const wrapper = useRef(null)

  return (
    <div ref={wrapper}>
      <Menu
        label={label}
        button={<Icon aria-hidden="true" size={16} />}
        buttonClassName={control}
        panelClassName="appearance-panel w-64 p-1.5"
        align={align}
      >
        {({ close }) => (
          <Options label={label} options={options} value={value} select={(id) => {
            onChange(id)
            close()
            wrapper.current?.querySelector('button')?.focus()
          }} />
        )}
      </Menu>
    </div>
  )
}
