# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview
This is an arXiv paper search UI built with Next.js 15, providing semantic search capabilities for academic papers. It's a client-side application that connects to an external search API service.

## Development Commands
- `npm run dev` - Start development server on http://localhost:3000
- `npm run build` - Build production application 
- `npm start` - Start production server
- `npm run lint` - Run ESLint code linting

## Environment Setup
Copy `.env.example` to `.env.local` and configure:
- `SEARCH_API_URL` - Required: URL of the backend search service API

## Architecture Overview

### Key Technologies
- **Next.js 15** with App Router (app/ directory structure)
- **MobX** for state management (observable stores in components)
- **TailwindCSS** for styling with custom gradient effects
- **TypeScript** for type safety
- **Radix UI** components for accessible UI primitives

### State Management Pattern
Uses MobX with `useLocalObservable` for component-level state management. The main search state is managed in `HomeContent.tsx` including:
- Search query and filters (categories, date ranges)
- Results and loading states 
- URL synchronization for shareable search links

### API Integration
- Frontend calls internal Next.js API routes (`/api/arxiv/*`)
- Internal routes proxy requests to external search service
- Search endpoint: `app/api/arxiv/search/route.ts`
- Paper detail endpoints: `app/api/arxiv/by-id/` and `app/api/arxiv/md/`

### Component Structure
- `app/HomeContent.tsx` - Main search interface with MobX store
- `components/ui/` - Reusable UI components built on Radix primitives
- `components/layout/` - Layout-specific components
- `lib/arxivCategories.ts` - Comprehensive arXiv category mappings
- `lib/utils.ts` - Utility functions (mainly Tailwind class merging)

### Styling Approach
Uses custom CSS variables and Tailwind classes for a sci-fi themed design:
- Dark gradient backgrounds with electric blue accents
- Custom fonts (Nunito Sans family)
- Animated loading states and hover effects
- Responsive design with mobile-first approach

### Key Features
- Real-time semantic search with external API
- Advanced filtering (categories, date ranges, sorting)
- URL synchronization for shareable searches
- Expandable paper abstracts and introductions
- Paper detail landing pages (`app/paper/[paper_id]/`)
- Links to original arXiv papers, PDFs, and markdown versions

## Docker Deployment
- `docker-compose.yml` configured for production deployment
- Dockerfile builds Next.js production image
- Exposes on port 3002 externally, 3000 internally
- Health checks via wget on localhost:3000

## Development Notes
- Uses strict TypeScript configuration
- ESLint configured with Next.js recommended rules
- No test framework currently configured
- Paper search results include rich metadata (citations, authors, categories, abstracts)
- Supports both current arXiv paper IDs and legacy formats in paper detail pages