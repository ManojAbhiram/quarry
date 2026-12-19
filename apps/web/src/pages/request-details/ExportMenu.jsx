import { useState } from 'react'
import { ChevronDown, Download, Loader2 } from 'lucide-react'
import { Menu, useToast } from '../../components/kit'

const FORMATS = [
  { id: 'csv', label: 'CSV (.csv)', failure: 'CSV' },
  { id: 'xlsx', label: 'Excel (.xlsx)', failure: 'Excel' },
  { id: 'pdf', label: 'PDF report (.pdf)', failure: 'PDF' },
]

/**
 * Export dropdown. `exporter(format)` returns a promise (it triggers the download). While one export runs the
 * menu shows a busy state and ignores further picks; a failure raises an error toast.
 */
export default function ExportMenu({ exporter, label = 'Export', disabled = false, scopes, initialScope }) {
  const toast = useToast()
  const [busy, setBusy] = useState(null)
  const [scope, setScope] = useState(initialScope)
  const chosen = scopes?.find((s) => s.id === scope)

  const run = async (format, close) => {
    if (busy || (scopes && !chosen?.count)) return
    close()
    setBusy(format.id)
    try {
      const result = scopes ? await exporter(format.id, chosen) : await exporter(format.id)
      if (result?.exported != null) toast.push({
        type: 'success',
        message: `Exported ${result.exported} ${result.exported === 1 ? 'company' : 'companies'}. ${result.omitted} omitted.`,
      })
    } catch (err) {
      console.error('Export failed:', err)
      toast.push({ type: 'error', message: `Could not export ${format.failure}. ${err?.isNetworkError ? 'Check your connection and try again.' : 'Please try again.'}` })
    } finally {
      setBusy(null)
    }
  }

  return (
    <Menu
      label={busy ? 'Exporting' : label}
      onOpenChange={(open) => { if (open && scopes) setScope(initialScope) }}
      buttonClassName="inline-flex h-10 items-center justify-center gap-2 rounded-md border border-line bg-surface px-4 text-sm font-semibold text-ink transition-colors hover:bg-head disabled:opacity-60"
      panelClassName={scopes ? 'w-64 max-w-[calc(100vw-2rem)] py-1' : 'w-52 py-1'}
      button={
        <>
          {busy ? <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" /> : <Download aria-hidden="true" className="h-4 w-4" />}
          <span>{busy ? 'Exporting…' : label}</span>
          <ChevronDown aria-hidden="true" className="h-4 w-4 text-muted" />
        </>
      }
    >
      {({ close }) => (
        <div role="group" aria-label="Export format">
          {scopes && <label className="mb-1 block border-b border-line px-4 py-3 text-sm font-semibold text-ink">
            Companies to export
            <select value={scope} aria-label="Companies to export" className="input mt-1 font-normal" onChange={(e) => setScope(e.target.value)}>
              {scopes.map((s) => <option key={s.id} value={s.id} disabled={!s.count}>{s.label} ({s.count})</option>)}
            </select>
            <span className="mt-2 block text-xs font-normal text-muted">
              {scope === 'all' && 'Includes excluded and unreviewed rows. '}
              {scope === 'filtered' && 'Includes all matching pages. '}
              {scope === 'selected' && 'Includes selections across all views. '}
              Suppressed records are omitted.
            </span>
          </label>}
          {FORMATS.map((format) => (
            <button
              key={format.id}
              type="button"
              disabled={disabled || Boolean(busy) || Boolean(scopes && !chosen?.count)}
              onClick={() => run(format, close)}
              className="flex h-10 w-full items-center px-4 text-left text-sm text-ink hover:bg-head disabled:opacity-60"
            >
              {format.label}
            </button>
          ))}
        </div>
      )}
    </Menu>
  )
}
