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

export type Category = 'bedsheets' | 'blankets' | 'shirts' | 'pants' | 'sweaters' | 'others'
export const CATEGORIES: { value: Category; label: string }[] = [
  { value: 'bedsheets', label: 'Bedsheets' },
  { value: 'blankets', label: 'Blankets' },
  { value: 'shirts', label: 'Shirts' },
  { value: 'pants', label: 'Pants' },
  { value: 'sweaters', label: 'Sweaters' },
  { value: 'others', label: 'Others' },
]
const CLOTHING_SIZES = [
  ['kids_s', 'Kids S'], ['kids_m', 'Kids M'], ['kids_l', 'Kids L'],
  ['adult_s', 'Adult S'], ['adult_m', 'Adult M'], ['adult_l', 'Adult L'], ['adult_xl', 'Adult XL'], ['adult_xxl', 'Adult XXL'],
] as const
const BEDDING_SIZES = [['single', 'Single'], ['double', 'Double']] as const
/** FR-4.2. Others has free-text sizes, so it has no list. */
export function sizesFor(category: Category): readonly (readonly [string, string])[] | null {
  if (category === 'others') return null
  return category === 'bedsheets' || category === 'blankets' ? BEDDING_SIZES : CLOTHING_SIZES
}
export function sizeLabel(size: string): string {
  return [...CLOTHING_SIZES, ...BEDDING_SIZES].find(([v]) => v === size)?.[1] ?? size
}
export function itemLabel(x: { category: Category; size: string; otherDescription?: string; type?: string }): string {
  const name = x.category === 'others' ? x.otherDescription : CATEGORIES.find((c) => c.value === x.category)?.label
  return [name, sizeLabel(x.size), x.type].filter(Boolean).join(' · ')
}

export type SizeChoice = { category: Category; size: string; otherDescription?: string }
export const emptyItem = (): SizeChoice => ({ category: 'blankets', size: 'single' })
export type Bundle = SizeChoice & {
  warehouseId: string
  bundleId: string
  type?: string
  count: number
  availableCount: number
  reservedCount: number
  handedOverCount: number
  unresolvedCount: number
  deliveredCount: number
  lostCount: number
  pieceWeightKg: number
  createdAt: string
}
export type Ping = {
  orderId: string
  pingId: string
  round: number
  warehouseArea: string
  shelterArea: string
  stayToWarehouseKm: number
  tripKm: number
  weightKg: number
  pieceCount: number
  expiresAt: string
}
export type AcceptStatus = 'pending' | 'won' | 'lost'
export type OrderStatus =
  | 'awaiting_volunteer' | 'confirmed' | 'trip_started' | 'at_warehouse' | 'wh_volunteer_reached' | 'goods_given'
  | 'goods_received' | 'at_shelter' | 'shelter_volunteer_reached' | 'awaiting_otp' | 'completed' | 'unassigned'
  | 'expired' | 'cancelled' | 'unresolved' | 'returned' | 'lost' | 'otp_flagged'
export type BundleQty = { bundleId: string; qty: number }
export type Party = { name: string; address: string; point: Point; phone: string }
export type VolunteerOrder = {
  orderId: string
  status: OrderStatus
  weightKg: number
  pieceCount: number
  bundles: BundleQty[]
  warehouseArea: string
  shelterArea: string
  tripId?: string
  deadline?: string
  codeTriesLeft?: number
  warehouse: Party
  shelter: Party
}
export type PlaceOrder = {
  orderId: string
  status: OrderStatus
  weightKg: number
  bundles: BundleQty[]
  typePreferences: TypePreference[]
  deadline?: string
  volunteer?: { name: string; phone: string }
  warehouse?: Party
  shelter?: Party
  gpsUnverified: boolean
  problem?: string
  createdAt: string
}
export type AdminOrder = {
  orderId: string
  runId: string
  status: OrderStatus
  warehouse: string
  shelter: string
  volunteer?: string
  weightKg: number
  bundles: BundleQty[]
  reason: string
  round?: number
  deadline?: string
  unassignedReason?: string
  gpsUnverified: boolean
  otpAttempts: number
  problem?: string
  createdAt: string
}
export type AdminRun = {
  runId: string
  trigger: string
  status: string
  startedAt: string
  finishedAt?: string
  error?: string
  instances: number
  leftOut: string[]
  orderCount: number
}
export type AdminFlag = { kind: string; entityId: string; place: string; note: string; canHandle: boolean }
export type Position = { point: Point; ts: string }
export type VolunteerStep = 'reached-warehouse' | 'goods-received' | 'reached-shelter' | 'goods-delivered'
export type BundleInput = SizeChoice & { type?: string; count: number }
export type TypePreference = { type: string; qty: number }
export type RequestLine = SizeChoice & { lineNo: number; qty: number; openQty: number; urgency: number; typePreference?: TypePreference }
export type ShelterRequest = {
  requestId: string
  instructions: string
  lines: RequestLine[]
  status: 'open' | 'partly_fulfilled' | 'fulfilled' | 'cancelled'
  readFlagged?: boolean
  createdAt: string
}
export type RequestLineInput = SizeChoice & { qty: number }
export type Correction = { lineNo: number; urgency: number; typePreference?: TypePreference }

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
  registerDevice: (token: string) => call<void>('POST', '/me/device', { token, platform: 'android' }),
  setAvailable: (available: boolean) => call<Me>('PATCH', '/me/availability', { available }),
  patchMe: (changes: Partial<Pick<Me, 'name' | 'phone' | 'volunteer' | 'place'>>) => call<Me>('PATCH', '/me', changes),
  listUsers: (role?: Role) => call<{ users: AdminUser[] }>('GET', '/admin/users' + (role ? `?role=${role}` : '')),
  createAccount: (body: object) => call<AdminUser>('POST', '/admin/users', body),
  adminOrders: (status?: string) => call<{ orders: AdminOrder[] }>('GET', '/admin/orders' + (status ? `?status=${status}` : '')),
  adminRuns: () => call<{ runs: AdminRun[] }>('GET', '/admin/runs'),
  adminRun: (runId: string) => call<AdminRun & { orders: AdminOrder[] }>('GET', `/admin/runs/${encodeURIComponent(runId)}`),
  adminCancel: (orderId: string, reason: string) => call<AdminOrder>('POST', `/admin/orders/${encodeURIComponent(orderId)}/cancel`, { reason }),
  adminMarkLost: (orderId: string) => call<AdminOrder>('POST', `/admin/orders/${encodeURIComponent(orderId)}/mark-lost`),
  simulateColdSnap: (district: string) => call<{ district: string; active: boolean; run: 'started' | 'quiet_hours' | 'no_shelters' }>('POST', '/admin/cold-snap', { district }),
  adminFlags: () => call<{ flags: AdminFlag[] }>('GET', '/admin/flags'),
  handleFlag: (kind: string, entityId: string) => call<{ flags: AdminFlag[] }>('POST', '/admin/flags/handled', { kind, entityId }),
  runAllocation: () => call<{ started: boolean }>('POST', '/admin/agents/agent1/run'),
  deactivate: (id: string) => call<AdminUser>('POST', `/admin/users/${encodeURIComponent(id)}/deactivate`),

  listBundles: () => call<{ bundles: Bundle[] }>('GET', '/bundles'),
  addBundle: (b: BundleInput) => call<Bundle>('POST', '/bundles', b),
  editBundle: (id: string, b: BundleInput) => call<Bundle>('PATCH', `/bundles/${id}`, b),
  deleteBundle: (id: string) => call<null>('DELETE', `/bundles/${id}`),

  listRequests: () => call<{ requests: ShelterRequest[] }>('GET', '/requests'),
  addRequest: (instructions: string, lines: RequestLineInput[]) => call<ShelterRequest>('POST', '/requests', { instructions, lines }),
  correctRequest: (id: string, corrections: Correction[]) => call<ShelterRequest>('PATCH', `/requests/${id}`, { corrections }),
  cancelRequest: (id: string) => call<ShelterRequest>('POST', `/requests/${id}/cancel`),

  listPings: () => call<{ pings: Ping[] }>('GET', '/pings'),
  acceptPing: (orderId: string, pingId: string) => call<{ status: AcceptStatus }>('POST', `/pings/${encodeURIComponent(orderId)}/accept`, { pingId }),
  pingStatus: (orderId: string) => call<{ status: AcceptStatus }>('GET', `/pings/${encodeURIComponent(orderId)}/status`),
  dismissPing: (orderId: string) => call<null>('POST', `/pings/${encodeURIComponent(orderId)}/dismiss`),

  myOrders: () => call<{ orders: VolunteerOrder[] }>('GET', '/me/orders'),
  myHistory: () => call<{ orders: VolunteerOrder[] }>('GET', '/me/history'),
  startTrip: (orderIds: string[]) => call<{ orders: VolunteerOrder[] }>('POST', '/trips', { orderIds }),
  postLocation: (point: Point, accuracyM: number) =>
    call<null>('POST', '/location', { point, accuracyM, ts: new Date().toISOString() }),
  step: (orderId: string, step: VolunteerStep, imHere = false, fix?: { point: Point; accuracy: number }) =>
    call<VolunteerOrder>(
      'POST',
      `/orders/${encodeURIComponent(orderId)}/${step}`,
      step.startsWith('reached') ? { imHere, ...(fix && !imHere ? { point: fix.point, accuracyM: fix.accuracy } : {}) } : undefined,
    ),
  submitCode: (orderId: string, code: string) => call<VolunteerOrder>('POST', `/orders/${encodeURIComponent(orderId)}/otp`, { code }),
  cancelOrder: (orderId: string, reason: string) => call<null>('POST', `/orders/${encodeURIComponent(orderId)}/cancel`, { reason }),

  placeOrders: (role: 'warehouse' | 'shelter') =>
    call<{ orders: PlaceOrder[] }>('GET', role === 'warehouse' ? '/warehouse/orders' : '/shelter/deliveries'),
  volunteerReached: (orderId: string) => call<PlaceOrder>('POST', `/orders/${encodeURIComponent(orderId)}/volunteer-reached`),
  reportProblem: (orderId: string, text: string) => call<PlaceOrder>('POST', `/orders/${encodeURIComponent(orderId)}/problem`, { text }),
  goodsReturned: (orderId: string) => call<PlaceOrder>('POST', `/orders/${encodeURIComponent(orderId)}/goods-returned`),
  goodsGiven: (orderId: string) => call<PlaceOrder>('POST', `/orders/${encodeURIComponent(orderId)}/goods-given`),
  orderLocation: (orderId: string) => call<Position>('GET', `/orders/${encodeURIComponent(orderId)}/location`),
  showCode: (orderId: string) => call<{ code: string; expiresAt: string }>('GET', `/orders/${encodeURIComponent(orderId)}/otp`),
  newCode: (orderId: string) => call<{ code: string; expiresAt: string }>('POST', `/orders/${encodeURIComponent(orderId)}/otp/regenerate`),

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
