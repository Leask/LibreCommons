/**
 * A generic fetch wrapper that handles common API request logic.
 * @param url The URL to fetch.
 * @param options The request options.
 * @returns The JSON response.
 * @throws An error if the fetch request fails or the response is not ok.
 */
async function fetcher(url: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(url, options);
  return response;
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
     */
    login: '/api/auth/login',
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
     */
    callback: '/api/auth/callback',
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
    fetchMdUrlByHash: (hash: string) => `/api/arxiv/md/${encodeURIComponent(hash)}`,
  },
  a2a: {
    /**
     * The A2A agent endpoint.
     */
    agent: '/api/a2a/agent',
    /**
     * The PubMed agent endpoint.
     */
    pubmed: '/api/a2a/pubmed',
  },
};