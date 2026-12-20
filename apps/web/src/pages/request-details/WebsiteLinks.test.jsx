import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ExtLink } from './ui'
import ManualAdds from './ManualAdds'

describe('company website links', () => {
  it.each([
    ['acme.test', 'https://acme.test'],
    ['  //www.acme.test/Pricing?q=One#plans ', 'https://www.acme.test/Pricing?q=One#plans'],
    ['https://acme.test', 'https://acme.test'],
    ['http://acme.test', 'http://acme.test'],
    ['HTTP://acme.test:8080/A', 'http://acme.test:8080/A'],
  ])('opens %s as an external website', (input, url) => {
    render(<ExtLink href={input}>Website</ExtLink>)
    expect(screen.getByRole('link')).toHaveAttribute('href', url)
  })

  it('does not create links for invalid or non-web addresses', () => {
    render(<>{['javascript:alert(1)', 'ftp://acme.test', 'https://', 'not a URL', '/path', 'user@acme.test'].map(
      (input) => <ExtLink key={input} href={input}>Website</ExtLink>,
    )}</>)
    expect(screen.queryByRole('link')).toBeNull()
  })

  it('handles saved company domains beginning with http', () => {
    render(<ManualAdds items={[{ company_name: 'Example', website: 'httpbin.test' }]} />)
    expect(screen.getByRole('link')).toHaveAttribute('href', 'https://httpbin.test')
  })
})
