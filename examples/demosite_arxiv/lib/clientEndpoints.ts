const ensureLeadingSlash = (value: string): string =>
  value.startsWith('/') ? value : `/${value}`

const ensureTrailingSlash = (value: string): string =>
  value.endsWith('/') ? value : `${value}/`

const normalizePrefix = (raw: string | undefined, fallback: string): string => {
  const source = raw?.trim() || fallback
  return ensureTrailingSlash(ensureLeadingSlash(source))
}

const authPrefix = normalizePrefix(process.env.NEXT_PUBLIC_AUTH_PREFIX, '/api/auth/')
const a2aPrefix = normalizePrefix(process.env.NEXT_PUBLIC_A2A_PREFIX, '/api/v1/')

export const clientEndpoints = {
  prefix: {
    auth: authPrefix,
    a2a: a2aPrefix,
  },
  auth: {
    me: `${authPrefix}me`,
    login: `${authPrefix}login`,
    logout: `${authPrefix}logout`,
    apiKeys: `${authPrefix}api-keys`,
  },
  a2a: {
    root: a2aPrefix,
  },
  build: (prefix: string, ...segments: string[]) =>
    segments.length ? `${ensureTrailingSlash(prefix)}${segments.join('/')}` : prefix,
} as const

export type ClientEndpoints = typeof clientEndpoints
