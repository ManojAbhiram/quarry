import { normalizeWebsite } from '../utils/website'

/** Lead and source URLs can come from user input, imports or older saved results. */
export default function WebsiteLink({ href, children, ...props }) {
  const url = normalizeWebsite(href)
  if (!url) return null
  return <a {...props} href={url} target="_blank" rel="noopener noreferrer">{children}</a>
}
