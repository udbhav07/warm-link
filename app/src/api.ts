// Client for the Warm Link HTTP API (HLD §5) and Cognito's public signup calls.
// Shapes mirror backend/src/warmlink/shared/api.py; JSON is camelCase.

declare const __API_URL__: string
declare const __USER_POOL_CLIENT_ID__: string
declare const __REGION__: string

export type Role = 'admin' | 'volunteer' | 'warehouse' | 'shelter'
export type Point = { lat: number; lng: number }
export type StayLocation = { label: string; point: Point }
export type VolunteerProfile = {
  stayLocations: StayLocation[]
  carryCapacityKg: number
  maxTripKm: number
  maxStayToWarehouseKm: number
  tripsPerDay: number
  available?: boolean
}
export type PlaceProfile = { orgName: string; address: string; point: Point; peopleHoused?: number }
export type Me = {
  userId: string
  role: Role
  name: string
  phone: string
  email: string
  volunteer?: VolunteerProfile
  place?: PlaceProfile
}
export type AdminUser = Me & { status: 'active' | 'deactivated'; state?: string; district?: string }
export type Tokens = { kind: 'tokens'; idToken: string; accessToken: string; refreshToken: string; expiresIn: number }
export type LoginResult = Tokens | { kind: 'new_password_required'; session: string }

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

const SESSION_KEY = 'warmlink.session'
type Session = { idToken: string; refreshToken: string; expiresAt: number }

export function saveSession(t: Tokens, refreshToken = t.refreshToken) {
  const s: Session = { idToken: t.idToken, refreshToken, expiresAt: Date.now() + (t.expiresIn - 60) * 1000 }
  localStorage.setItem(SESSION_KEY, JSON.stringify(s))
}
export const hasSession = () => localStorage.getItem(SESSION_KEY) !== null
export const signOut = () => localStorage.removeItem(SESSION_KEY)

async function idToken(): Promise<string> {
  const raw = localStorage.getItem(SESSION_KEY)
  if (!raw) throw new ApiError(401, 'signed_out', 'Please log in.')
  const s: Session = JSON.parse(raw)
  if (Date.now() < s.expiresAt) return s.idToken
  // Refresh with Cognito directly; the refresh token is never sent to our API.
  try {
    const r = await cognito('InitiateAuth', {
      AuthFlow: 'REFRESH_TOKEN_AUTH',
      ClientId: __USER_POOL_CLIENT_ID__,
      AuthParameters: { REFRESH_TOKEN: s.refreshToken },
    })
    const a = r.AuthenticationResult
    saveSession({ kind: 'tokens', idToken: a.IdToken, accessToken: a.AccessToken, refreshToken: s.refreshToken, expiresIn: a.ExpiresIn })
    return a.IdToken
  } catch {
    signOut()
    throw new ApiError(401, 'signed_out', 'Your session ended. Please log in again.')
  }
}

async function call<T>(method: string, path: string, body?: unknown, auth = true): Promise<T> {
  const headers: Record<string, string> = { 'content-type': 'application/json' }
  if (auth) headers.authorization = `Bearer ${await idToken()}`
  let res: Response
  try {
    res = await fetch(__API_URL__ + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
  } catch {
    throw new ApiError(0, 'offline', "Can't reach Warm Link. Check your connection.")
  }
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new ApiError(res.status, data?.code ?? 'error', data?.message ?? 'Something went wrong.')
  return data as T
}

// Cognito's public API (signup, code confirmation, token refresh) needs no AWS credentials.
async function cognito(action: string, body: object) {
  const res = await fetch(`https://cognito-idp.${__REGION__}.amazonaws.com/`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-amz-json-1.1', 'x-amz-target': `AWSCognitoIdentityProviderService.${action}` },
    body: JSON.stringify(body),
  })
  const data = await res.json()
  if (!res.ok) {
    // Trigger errors arrive as "PreSignUp failed with error <our message>."
    const msg: string = data.message ?? 'Something went wrong.'
    throw new ApiError(res.status, data.__type ?? 'error', msg.replace(/^\w+ failed with error /, ''))
  }
  return data
}

export const api = {
  login: (identifier: string, password: string) => call<LoginResult>('POST', '/login', { identifier, password }, false),
  newPassword: (identifier: string, session: string, newPassword: string) =>
    call<Tokens>('POST', '/login/new-password', { identifier, session, newPassword }, false),
  me: () => call<Me>('GET', '/me'),
  patchMe: (changes: Partial<Pick<Me, 'name' | 'phone' | 'volunteer' | 'place'>>) => call<Me>('PATCH', '/me', changes),
  listUsers: (role?: Role) => call<{ users: AdminUser[] }>('GET', '/admin/users' + (role ? `?role=${role}` : '')),
  createAccount: (body: object) => call<AdminUser>('POST', '/admin/users', body),
  deactivate: (id: string) => call<AdminUser>('POST', `/admin/users/${encodeURIComponent(id)}/deactivate`),

  signUp: (name: string, email: string, phone: string, password: string) =>
    cognito('SignUp', {
      ClientId: __USER_POOL_CLIENT_ID__,
      Username: email.trim().toLowerCase(),
      Password: password,
      UserAttributes: [
        { Name: 'email', Value: email.trim().toLowerCase() },
        { Name: 'name', Value: name.trim() },
        { Name: 'phone_number', Value: toE164(phone) },
      ],
    }),
  confirmSignUp: (email: string, code: string) =>
    cognito('ConfirmSignUp', { ClientId: __USER_POOL_CLIENT_ID__, Username: email.trim().toLowerCase(), ConfirmationCode: code.trim() }),
  resendCode: (email: string) =>
    cognito('ResendConfirmationCode', { ClientId: __USER_POOL_CLIENT_ID__, Username: email.trim().toLowerCase() }),
}

export function toE164(phone: string): string {
  const digits = phone.replace(/[\s\-()]/g, '')
  if (/^\d{10}$/.test(digits)) return '+91' + digits
  if (/^91\d{10}$/.test(digits)) return '+' + digits
  return digits
}
