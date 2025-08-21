import { NextRequest, NextResponse } from 'next/server';

export async function POST(request: NextRequest) {
  try {
    // a new search request
    const body = await request.json();
    const { query, options, max_results = 20 } = body;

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
    return NextResponse.json(data);

  } catch (error) {
    console.error('Search error:', error);
    return NextResponse.json(
      { error: 'Internal server error' },
      { status: 500 }
    );
  }
}