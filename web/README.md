# arxiv-search-ui

A knowledge base search interface built with Next.js, providing semantic search capabilities for arxiv papers.

## Features

- 🔍 Text Semantic Search
- 📱 Responsive Design
- 🎨 Modern UI
- ⚡ Fast Search Response
- 🎯 Accurate Search Results

## Tech Stack

- Next.js 15
- React 18
- MobX
- TailwindCSS
- TypeScript

## Development Setup

Install dependencies:

```bash
npm install
```

Configure environment variables:

```bash
cp .env.example .env.local
```

Environment variables:

- `SEARCH_API_URL`: Optional internal API service root for server-side proxy requests. Recommended in containerized deployments.
- `API_PUBLIC_ROOT`: Optional public API service root for server-side proxy requests
- `NEXT_PUBLIC_BASE_URL`: Public base URL of the frontend (used for OAuth callback redirects and client-side requests). Must match your site origin (e.g., `http://localhost:3000` or `https://yourdomain.com`).

Optional:

- `NEXT_PUBLIC_DEMOSITE_THEME`: Theme identifier (`default` or `sage`, defaults to `default`)

## Development

```bash
npm run dev
```

Visit http://localhost:3000 to view the application.

## Production Deployment

### Using Docker

Build the image:

```bash
docker compose build
```

Run the container:

```bash
docker compose up -d
```

### Manual Deployment

Build the project:

```bash
npm run build
```

Start the service:

```bash
npm run start
```

## Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| SEARCH_API_URL | Optional internal API service root for server-side proxy requests; preferred for in-cluster callback proxying | No |
| API_PUBLIC_ROOT | Optional public API service root for server-side proxy requests | No |
| NEXT_PUBLIC_BASE_URL | Public base URL of the frontend (used for redirects and client-side requests) | Yes |
| NEXT_PUBLIC_DEMOSITE_THEME | Theme identifier (`default` or `sage`) | No |

## Project Structure

```
app/                # Next.js application directory
├── search/         # Search UI
│   └── AgentClient.tsx # Home page component used by page.tsx
├── api/            # API routes
│   └── arxiv/
├── favicon.ico     # Favicon
├── fonts/          # Fonts
├── globals.css     # Global styles
├── layout.tsx      # Layout component
└── page.tsx        # Page component
components/         # React components
├── layout/         # Layout components
│   └── LoadingSpinner.tsx
└── ui/             # UI components
lib/                # Library files
├── arxivCategories.ts # arXiv categories
├── auth.ts         # Authentication
└── utils.ts        # Utility functions
public/             # Public assets
├── file.svg
├── globe.svg
├── next.svg
├── placeholder-image.png
├── vercel.svg
└── window.svg
```

## Home Page

- The root page `app/page.tsx` renders `AgentClient` from `app/search/AgentClient.tsx`.
- The previously unused `HomeContent.tsx` has been removed to avoid confusion.

## License

[Add license information]
