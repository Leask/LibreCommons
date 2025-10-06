# Repository Guidelines

## Project Structure & Modules
- `app/`: Next.js app router (pages: `page.tsx`, `layout.tsx`, API routes under `app/api/`).
- `components/`: Reusable React components (`layout/`, `ui/`). Prefer colocating small helpers.
- `lib/`: Utilities and domain helpers (e.g., `arxivCategories.ts`).
- `public/`: Static assets served at root path.
- Top-level config: `next.config.ts`, `tailwind.config.ts`, `tsconfig.json`, `.eslintrc.json`.

## Build, Test, and Development
- Install: `npm install`
- Local dev: `npm run dev` (or `./run`) — starts Next on `http://localhost:3000`.
- Lint: `npm run lint` — Next/ESLint rules.
- Build: `npm run build` — production bundle.
- Start: `npm run start` — run built app.
- Docker: `docker compose build && docker compose up -d`.

## Coding Style & Naming
- Language: TypeScript + React + Next.js App Router.
- Indentation: 2 spaces; keep imports sorted and minimal.
- Components: PascalCase files (e.g., `HomeContent.tsx`).
- Hooks/util vars: camelCase; constants UPPER_SNAKE_CASE.
- Pages/layouts in `app/`: framework names are lowercase (`page.tsx`, `layout.tsx`).
- Styling: TailwindCSS; prefer utility classes and `components/ui` for shared primitives.
- Run `npm run lint` before pushing; fix warnings where feasible.

## Testing Guidelines
- Current repo has no formal test suite. Recommended:
  - Unit/UI: React Testing Library + Vitest/Jest (`*.test.tsx` colocated with components).
  - E2E: Playwright (`e2e/` directory). CI target: ≥80% critical-path coverage.
- Example: `npm test` (once configured) and `npx playwright test` for E2E.

## Commit & Pull Requests
- Commits: Prefer Conventional Commits (`feat:`, `fix:`, `chore:`). Keep messages imperative and concise.
- PRs must include:
  - Clear description, linked issue, and rationale.
  - Screenshots/GIFs for UI changes.
  - Notes on env/config changes; update `README.md` if needed.
  - Checklist: lint passes; build succeeds; manual smoke test done.

## Security & Configuration
- Env vars live in `.env.local` (never commit secrets). See `.env.example`.
- Required: `SEARCH_API_URL` (search service endpoint).
- Review third‑party URLs and user input handling in API routes under `app/api/`.
