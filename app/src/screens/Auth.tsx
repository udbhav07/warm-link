// Shared login (FR-2.2, FR-2.4), volunteer-only signup with email code (FR-2.4a), and the first-login password step
// for accounts an Admin created.
import { useState } from 'react'
import { api, saveSession } from '../api'
import { Field, Form, LinkButton } from '../ui'

export function Login(props: { onDone: () => void; onSignup: () => void }) {
  const [identifier, setIdentifier] = useState('')
  const [password, setPassword] = useState('')
  const [challenge, setChallenge] = useState<string | null>(null)

  if (challenge) {
    return <NewPassword identifier={identifier} session={challenge} onDone={props.onDone} />
  }
  return (
    <Form
      title="Warm Link"
      submit="Log in"
      onSubmit={async () => {
        const r = await api.login(identifier, password)
        if (r.kind === 'new_password_required') return setChallenge(r.session)
        saveSession(r)
        props.onDone()
      }}
      footer={<LinkButton onClick={props.onSignup}>New volunteer? Sign up</LinkButton>}
    >
      <Field label="Email or phone" value={identifier} onChange={setIdentifier} autoComplete="username" />
      <Field label="Password" value={password} onChange={setPassword} type="password" autoComplete="current-password" />
    </Form>
  )
}

function NewPassword(props: { identifier: string; session: string; onDone: () => void }) {
  const [password, setPassword] = useState('')
  return (
    <Form
      title="Set your password"
      submit="Save and continue"
      onSubmit={async () => {
        saveSession(await api.newPassword(props.identifier, props.session, password))
        props.onDone()
      }}
    >
      <p>An admin created this account. Choose your own password to finish.</p>
      <Field label="New password" value={password} onChange={setPassword} type="password" autoComplete="new-password" />
      <p className="hint">At least 8 characters, with upper and lower case letters and a number.</p>
    </Form>
  )
}

export function Signup(props: { onDone: () => void; onLogin: () => void }) {
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [phone, setPhone] = useState('')
  const [password, setPassword] = useState('')
  const [codeSent, setCodeSent] = useState(false)
  const [code, setCode] = useState('')

  if (codeSent) {
    return (
      <Form
        title="Check your email"
        submit="Confirm"
        onSubmit={async () => {
          await api.confirmSignUp(email, code)
          const r = await api.login(email, password)
          if (r.kind === 'tokens') saveSession(r)
          props.onDone()
        }}
        footer={<LinkButton onClick={() => api.resendCode(email)}>Send the code again</LinkButton>}
      >
        <p>We sent a code to {email}.</p>
        <Field label="Code" value={code} onChange={setCode} inputMode="numeric" autoComplete="one-time-code" />
      </Form>
    )
  }
  return (
    <Form
      title="Volunteer signup"
      submit="Sign up"
      onSubmit={async () => {
        await api.signUp(name, email, phone, password)
        setCodeSent(true)
      }}
      footer={<LinkButton onClick={props.onLogin}>Already have an account? Log in</LinkButton>}
    >
      <Field label="Name" value={name} onChange={setName} autoComplete="name" />
      <Field label="Email" value={email} onChange={setEmail} type="email" inputMode="email" autoComplete="email" />
      <Field label="Phone (10 digits)" value={phone} onChange={setPhone} type="tel" inputMode="tel" autoComplete="tel-national" />
      <Field label="Password" value={password} onChange={setPassword} type="password" autoComplete="new-password" />
      <p className="hint">At least 8 characters, with upper and lower case letters and a number.</p>
    </Form>
  )
}
