const ensureLeadingSlash = (value: string): string =>
  value.startsWith('/') ? value : `/${value}`

//const trimTrailingSlash = (value: string): string =>
//  value.replace(/\/+$/, '')

const normalizePrefix = (raw: string | undefined, fallback: string): string => {
  const source = raw?.trim() || fallback
  return ensureLeadingSlash(source) || '/'
}

const joinSegments = (prefix: string, ...segments: string[]): string => {
  const base = prefix
  if (segments.length === 0) {
    return base || '/'
  }
  const normalized = segments
    .map(segment => segment.trim())
    .filter(Boolean)
    .map(segment => segment.replace(/^\/+/, '').replace(/\/+$/, ''))
  if (normalized.length === 0) {
    return base || '/'
  }
  return `${base}/${normalized.join('/')}`
}

const authPrefix = normalizePrefix(process.env.NEXT_PUBLIC_AUTH_PREFIX, '/auth/')
const apiPrefix = normalizePrefix(process.env.NEXT_PUBLIC_API_PREFIX, '/api/')
const a2aPrefix = normalizePrefix(process.env.NEXT_PUBLIC_A2A_PREFIX, '/a2a/')

export const clientEndpoints = {
  prefix: {
    auth: authPrefix,
    api: apiPrefix,
    a2a: a2aPrefix,
  },
  auth: {
    me: joinSegments(authPrefix, 'me'),
    login: joinSegments(authPrefix, 'login'),
    logout: joinSegments(authPrefix, 'logout'),
    apiKeys: joinSegments(authPrefix, 'api-keys'),
  },
  api: {
    arxivSearch: joinSegments(apiPrefix, 'arxiv', 'search'),
    pubmedA2A: joinSegments(apiPrefix, 'pubmed', 'a2a'),
  },
  a2a: {
    root: joinSegments(a2aPrefix),
  },
  build: (prefix: string, ...segments: string[]) => joinSegments(prefix, ...segments),
} as const

export type ClientEndpoints = typeof clientEndpoints
