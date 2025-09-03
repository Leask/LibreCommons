import { NextRequest, NextResponse } from 'next/server';
import { feedCache } from '@/lib/cache';

export async function POST(request: NextRequest) {
  try {
    // a new search request
    const body = await request.json();
    const { query, options, max_results = 20 } = body;

    // Cache key independent of offset pagination (service currently returns fixed set)
    const key = JSON.stringify({ v: 1, route: 'search', query, options, max_results });
    const cached = feedCache.get(key);
    if (cached) {
      return NextResponse.json(cached);
    }

    // call new search service
    const searchResponse = await fetch(`${process.env.SEARCH_API_URL}/api/v1/arxiv/query`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'accept': 'application/json'
      },
      body: JSON.stringify({
        query,
        options,
        max_results
      })
    });

    if (!searchResponse.ok) {
      const error = await searchResponse.json();
      return NextResponse.json(
        { error: error.detail || 'Search service error' },
        { status: searchResponse.status }
      );
    }

    const data = await searchResponse.json();
    // short TTL for searches
    feedCache.set(key, data, 30_000);
    return NextResponse.json(data);

  } catch (error) {
    console.error('Search error:', error);
    return NextResponse.json(
      { error: 'Internal server error' },
      { status: 500 }
    );
  }
}
