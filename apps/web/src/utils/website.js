export const WEBSITE_ERROR = 'Enter a website like example.com, http://example.com or https://example.com.'

/** Accept a website or a bare domain. Never turn a non-web scheme into a clickable link. */
export function normalizeWebsite(value) {
  if (typeof value !== 'string') return ''
  const raw = value.trim()
  if (!raw || /[\s\\]/.test(raw)) return ''
  const prefix = raw.match(/^(?:([a-z][a-z0-9+.-]*):)?\/\//i)
  const scheme = prefix?.[1]?.toLowerCase() || 'https'
  if (scheme !== 'http' && scheme !== 'https') return ''
  const address = raw.slice(prefix?.[0].length || 0)
  const host = address.split(/[/?#]/, 1)[0]
  if (!host || host.includes('@') || host.endsWith(':')) return ''
  const url = scheme + '://' + address
  try {
    const { hostname, port } = new URL(url)
    if ((!hostname.includes('.') && !hostname.startsWith('[')) || port === '0') return ''
    return url
  } catch {
    return ''
  }
}

/** Company identity ignores www, ports and paths. Keep them in the clickable URL. */
export function domainOf(value) {
  const url = normalizeWebsite(value)
  return url ? new URL(url).hostname.replace(/^www\./, '') : ''
}
