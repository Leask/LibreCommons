/**
 * Resolve API root for server-side requests.
 * Priority:
 * 1) `NEXT_PUBLIC_BASE_URL` if explicitly provided (ensures consistent origin for SSR).
 * 2) Derive from request headers (behind reverse proxies, e.g., Caddy).
 * 3) Fallback to `http://localhost:${PORT||3000}` for local development.
 */
async function resolveServerApiRoot(): Promise<string> {
  // Prefer explicit public base URL when available
  const envBase = process.env.NEXT_PUBLIC_BASE_URL
  if (envBase) return envBase

  // Otherwise try to reconstruct origin from incoming request headers
  try {
    const mod = await import('next/headers')
    const h = await mod.headers()
    const proto = h.get('x-forwarded-proto') || 'http'
    const host = h.get('x-forwarded-host') || h.get('host') || ''
    if (host) return `${proto}://${host}`
  } catch { /* ignore */ }

  // Final fallback for local dev
  const port = process.env.PORT || '3000'
  return `http://localhost:${port}`
}

/**
 * A generic fetch wrapper that handles common API request logic.
 * Ensures absolute URL usage in server-side environments.
 * @param url The URL path to fetch (may be relative, e.g., "/api/..." ).
 * @param options The request options.
 * @returns The fetch Response object.
 */
async function fetcher(url: string, options?: RequestInit): Promise<Response> {
  const isServer = typeof window === 'undefined'
  const base = isServer ? await resolveServerApiRoot() : ''
  const finalUrl = base ? `${base}${url}` : url
  const response = await fetch(finalUrl, options)
  return response
}

/**
 * A typed API client for the application.
 */
export const api = {
  auth: {
    /**
     * Fetches the current user.
     * @returns The fetch response.
     */
    fetchUserInfo: () => fetcher('/api/auth/me', {
      method: 'GET',
      credentials: 'include',
      headers: {
        accept: 'application/json',
      },
    }),
    /**
     * Url for logging in.
     * @returns The login URL.
     */
    /**
     * Returns login URL as a relative path so Caddy can proxy.
     */
    login: () => `/api/auth/login`,
    /**
     * Logs the user out.
     * @returns The fetch response.
     */
    logout: () => fetcher('/api/auth/logout', {
      method: 'POST',
      credentials: 'include'
    }),
    /**
     * The callback URL for authentication.
     * @returns The callback URL.
     */
    /**
     * Returns auth callback URL as a relative path.
     */
    callback: () => `/api/auth/callback`,
    /**
     * Fetches the list of API keys.
     * @returns The fetch response.
     */
    fetchApiKeys: () => fetcher('/api/auth/api-keys', {
      method: 'GET',
      credentials: 'include',
      headers: {
        accept: 'application/json',
      },
    }),
    /**
     * Creates a new API key.
     * @returns The fetch response.
     */
    createApiKey: () => fetcher('/api/auth/api-keys', {
      method: 'POST',
      credentials: 'include',
      headers: {
        accept: 'application/json',
      },
    }),
    /**
     * Deletes an API key.
     * @param id The ID of the API key to delete.
     * @returns The fetch response.
     */
    deleteApiKey: (id: string) => fetcher(`/api/auth/api-keys/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      credentials: 'include',
      headers: {
        accept: 'application/json',
      },
    }),
  },
  session: {
    /**
     * Fetches a session by its ID.
     * @param id The ID of the session to fetch.
     * @returns The fetch response.
     */
    fetchSessionById: (id: string) => fetcher(`/api/session/${encodeURIComponent(id)}`),
  },
  arxiv: {
    /**
     * Searches arXiv.
     * @param query The search query.
     * @returns The fetch response.
     */
    search: (body: any) => fetcher(`/api/arxiv/search`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify(body),
    }),
    /**
     * Fetches the markdown for an arXiv paper by its ID.
     * @param id The ID of the paper to fetch.
     * @returns The fetch response.
     */
    fetchMarkdownById: (id: string) => fetcher(`/api/arxiv/markdown/${encodeURIComponent(id)}`),
    /**
     * Fetches the markdown URL for an arXiv paper by its hash.
     * @param hash The hash of the paper to fetch.
     * @returns The markdown URL. 
     */
    /**
     * Returns markdown URL for a paper hash as a relative path.
     */
    fetchMdUrlByHash: (hash: string) => `/api/arxiv/md/${encodeURIComponent(hash)}`,
    /**
     * Fetches arXiv paper metadata by abstract hash.
     * This endpoint returns JSON with `paper` containing authors and other fields.
     * @param hash The internal abstract hash string.
     * @returns The fetch response for the metadata request.
     */
    fetchMetaByHash: (hash: string) => fetcher(`/api/arxiv/meta/${encodeURIComponent(hash)}`),
    /**
     * Builds an arXiv author search URL for a given display name.
     * Spaces will be represented as plus signs to match existing link style.
     * @param name The author display name (e.g., "A. Budzanowski").
     * @returns A fully qualified arXiv author search URL string.
     */
    authorSearchUrl: (name: string) => {
      const encoded = encodeURIComponent(name).replace(/%20/g, '+')
      return `https://arxiv.org/search/?searchtype=author&query=${encoded}`
    },
  },
  pubmed: {
    /**
     * Fetches PubMed article by UUID.
     * The UUID is extracted from preview links like
     * "https://commons.ii.inc/api/pubmed/md/<uuid>".
     * @param uuid The PubMed article UUID.
     * @returns The fetch response containing article metadata.
     */
    articleByUuid: (uuid: string) => fetcher(`/api/pubmed/article/${encodeURIComponent(uuid)}?identifier_type=uuid`),
  },
  a2a: {
    /**
     * The A2A agent endpoint.
     * @returns The A2A agent URL.
     */
    /**
     * Returns A2A agent endpoint as a relative path.
     */
    agent: () => `/api/arxiv/a2a`,
    /**
     * The PubMed agent endpoint.
     * @returns The PubMed agent URL.
     */
    /**
     * Returns PubMed agent endpoint as a relative path.
     */
    pubmed: () => `/api/pubmed/a2a`,
  },
};