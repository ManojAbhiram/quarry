import { useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { Button, Field } from '../components/kit'
import { AuthLayout, AuthLink, FormAlert, PasswordField, EMAIL_RE, describeError, useForm } from './auth/authKit'
import GoogleAuthLink, { AuthDivider } from './auth/GoogleAuthLink'

const WRONG_CREDENTIALS = 'Incorrect email or password. If you signed up with Google, use Continue with Google.'

export default function Login() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [error, setError] = useState(
    searchParams.get('error') === 'google_auth_failed' ? { message: 'Google sign-in failed. Please try again.' } : null,
  )
  const [loading, setLoading] = useState(false)
  const busy = useRef(false)

  const form = useForm(
    { email: '', password: '' },
    {
      email: (v) => (!v.trim() ? 'Enter your email address.' : !EMAIL_RE.test(v.trim()) ? 'Enter a valid email address.' : ''),
      password: (v) => (!v ? 'Enter your password.' : ''),
    },
  )

  const submit = async (e) => {
    e?.preventDefault()
    if (busy.current) return
    form.touchAll()
    if (form.hasErrors()) return
    busy.current = true
    setLoading(true)
    setError(null)
    try {
      await login(form.values.email.trim(), form.values.password)
      navigate('/')
    } catch (err) {
      const wrong = err?.status && err.status < 500 && err.status !== 429
      setError(wrong ? { message: WRONG_CREDENTIALS } : { ...describeError(err, { fallback: 'Sign in failed. Please try again.' }), retryFn: submit })
    } finally {
      busy.current = false
      setLoading(false)
    }
  }

  return (
    <AuthLayout
      title="Sign in"
      description="Welcome back to Quarry."
      footer={
        <>
          New to Quarry? <AuthLink to="/register">Create an account</AuthLink>
        </>
      }
    >
      <GoogleAuthLink disabled={loading} />
      <AuthDivider />
      <form onSubmit={submit} noValidate className="space-y-4">
        <FormAlert error={error} disabled={loading} />
        <Field label="Email" type="email" name="email" autoComplete="email" autoFocus required placeholder="you@company.com" {...form.bind('email')} />
        <PasswordField label="Password" name="password" autoComplete="current-password" required {...form.bind('password')} />
        <div className="-mt-2 text-right text-sm">
          <AuthLink to="/forgot-password" className="inline-flex min-h-10 items-center">
            Forgot password?
          </AuthLink>
        </div>
        <Button type="submit" loading={loading} className="w-full">
          {loading ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
    </AuthLayout>
  )
}
