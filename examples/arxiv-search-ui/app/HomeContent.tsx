'use client';

import { useEffect, useRef, useState, useMemo } from 'react';
import { useLocalObservable, observer } from 'mobx-react-lite';
import LoadingSpinner from '@/components/layout/LoadingSpinner';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Card } from '@/components/ui/card';
import ReactMarkdown from 'react-markdown';


interface SearchResult {
  paper_id: string;
  url: string;
  title: string;
  abstract: string;
  authors: string[];
  categories: string[];
  citation_count: number;
  pub_date_year_month: number;
}

import { DatePicker } from '@/components/ui/date-picker';
import { format } from 'date-fns';
import { MultiSelect } from "@/components/ui/multi-select";
import { categoryOptions } from '@/lib/arxivCategories';

const ITEMS_PER_PAGE = 20;

const categoryMap = new Map(categoryOptions.map(opt => [opt.value, opt.label]));

export const HomeContent = observer(() => {
  const [isClient, setIsClient] = useState(false);

  const store = useLocalObservable(() => ({
    // 状态
    searchText: '',
    results: [] as SearchResult[],
    textSearchLoading: false,
    error: null as string | null,
    hasSearched: false,
    date_range_start: undefined as Date | undefined,
    date_range_end: undefined as Date | undefined,
    categories: [] as string[],

    // 计算属性
    get isLoading() {
      return this.textSearchLoading;
    },

    // actions
    setSearchText(text: string) {
      this.searchText = text;
    },
    setDateRangeStart(date?: Date) {
      this.date_range_start = date;
    },
    setDateRangeEnd(date?: Date) {
      this.date_range_end = date;
    },
    setCategories(categories: string[]) {
      this.categories = categories;
    },

    async handleTextSearch() {
      if (!this.searchText.trim()) return;
      
      try {
        this.textSearchLoading = true;
        this.error = null;
        this.results = [];
        this.hasSearched = true;

        const body: {
          max_results: number;
          query: string;
          options: {
            date_range_start?: string;
            date_range_end?: string;
            categories?: string[];
          };
        } = {
          max_results: ITEMS_PER_PAGE,
          query: this.searchText,
          options: {},
        };

        if (this.categories && this.categories.length > 0) {
          body.options.categories = this.categories;
        }

        if (this.date_range_start) {
          body.options.date_range_start = format(this.date_range_start, 'yyyyMM');
        }
        if (this.date_range_end) {
          body.options.date_range_end = format(this.date_range_end, 'yyyyMM');
        }

        const response = await fetch('/api/arxiv/search', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json'
          },
          body: JSON.stringify(body),
        });

        if (!response.ok) {
          const errorData = await response.json().catch(() => ({}));
          throw new Error(errorData.detail || `Search failed with status: ${response.status}`);
        }

        const data = await response.json();
        this.results = data.papers;
      } catch (error) {
        console.error('Search error:', error);
        this.error = error instanceof Error ? error.message : 'Failed to perform search. Please try again.';
      } finally {
        this.textSearchLoading = false;
      }
    },
  }));

  useEffect(() => {
    setIsClient(true);
  }, []);

  const startNewTextSearch = () => {
    store.handleTextSearch();
  };

  useEffect(() => {
    if (!store.hasSearched) return;
    
    // 如果有搜索文本，重新执行文本搜索
    if (store.searchText.trim()) {
      store.handleTextSearch();
    }
  }, [store]);

  const searchResults = useMemo(() => (
    store.results.length > 0 && (
      <div className="space-y-4">
        <h2 className="text-xl font-semibold">Results</h2>
        <div className="flex flex-col gap-4">
          {store.results.map((result, index) => (
            <Card 
              key={result.paper_id || (result.url + index)} 
              className="p-4 cursor-pointer hover:shadow-lg transition-shadow flex flex-col"
              onClick={() => window.open(result.url, '_blank')}
            >
              <h3 className="text-lg font-semibold mb-2 text-gray-900 hover:underline">
                {result.title}
              </h3>
              <p className="text-sm text-gray-600 mb-2"><strong>Authors:</strong> {result.authors.join(', ')}</p>
              <p className="text-sm text-gray-600 mb-2"><strong>Category:</strong> {result.categories.join(', ')}</p>
              <div className="prose prose-sm max-w-none text-gray-700 line-clamp-6 mb-4 flex-grow">
                <ReactMarkdown>{result.abstract}</ReactMarkdown>
              </div>
              <div className="text-xs text-gray-500 mt-auto pt-2 border-t border-gray-200">
                <span>Published: {result.pub_date_year_month}</span>
                <span className="mx-2">|</span>
                <span>Citations: {result.citation_count}</span>
              </div>
            </Card>
          ))}
        </div>
      </div>
    )
  ), [store.results]);

  if (!isClient) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-background">
        <LoadingSpinner />
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-gradient-to-br from-pure-black via-dark-gray to-pure-black relative overflow-hidden">
      {/* Background Effects */}
      <div className="absolute inset-0 bg-[radial-gradient(circle_at_50%_50%,rgba(0,212,255,0.08),transparent_50%)]" />
      <div className="absolute top-0 left-0 w-full h-full bg-[linear-gradient(45deg,transparent_30%,rgba(0,212,255,0.03)_50%,transparent_70%)]" />
      
      <div className="container mx-auto px-4 py-16 relative z-10">
        <div className="flex flex-col gap-12 max-w-[1200px] mx-auto">
          {/* Header with theme toggle */}
          <div className="flex justify-between items-start">
            <div className="text-center space-y-4 flex-1">
              <h1 className="gradient-text glow-effect">arXiv Intelligence</h1>
              <p className="text-muted-foreground text-lg max-w-2xl mx-auto">
                Discover cutting-edge research with AI-powered search and analysis
              </p>
            </div>

          </div>

          {/* Search Section */}
          <Card className="relative z-20 p-8 bg-card/80 backdrop-blur-xl border-border/50 shadow-2xl">
            <div className="flex gap-4 mb-8">
              <div className="relative flex-1">
                <Input
                  type="text"
                  placeholder="Search arXiv papers with AI precision..."
                  value={store.searchText}
                  onChange={(e) => store.setSearchText(e.target.value)}
                  className="h-12 bg-input/50 border-border/50 focus:border-primary focus:ring-primary/20 text-foreground placeholder:text-muted-foreground"
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      startNewTextSearch();
                    }
                  }}
                />
                <div className="absolute inset-0 rounded-lg bg-gradient-to-r from-electric-blue/10 via-cyber-purple/10 to-neon-green/10 pointer-events-none opacity-0 group-hover:opacity-100 transition-opacity" />
              </div>
              <Button 
                onClick={startNewTextSearch} 
                disabled={store.isLoading}
                className="h-12 px-8 bg-gradient-to-r from-electric-blue to-cyber-blue hover:from-electric-blue/90 hover:to-cyber-blue/90 text-white font-nunito-sans font-semibold shadow-lg hover:shadow-xl transition-all duration-300"
              >
                {store.textSearchLoading ? (
                  <div className="flex items-center gap-2">
                    <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                    Searching...
                  </div>
                ) : (
                  'Search'
                )}
              </Button>
            </div>
            <div className="flex lg:flex-row flex-col gap-4">

              <div className="flex-1 flex items-center gap-2">
                <label htmlFor="category" className="text-sm font-medium text-foreground">Categories:</label>
                <div className='flex-1'>
                  <MultiSelect
                    options={categoryOptions}
                    onValueChange={store.setCategories}
                    defaultValue={store.categories}
                    placeholder="Select categories"
                    maxCount={3}
                    className="w-full"
                  />
                </div>
              </div>
              <div className="flex items-center gap-2">
                <label htmlFor="start-date" className="flex-shrink-0 text-sm font-medium text-foreground">Publish date: from</label>

                <DatePicker date={store.date_range_start} setDate={store.setDateRangeStart} />
              </div>
              <div className="flex items-center gap-2">
                <label htmlFor="end-date" className="text-sm font-medium text-foreground">to</label>
                <DatePicker date={store.date_range_end} setDate={store.setDateRangeEnd} />
              </div>
            </div>
          </Card>

          {/* Loading Spinner */}
          {store.isLoading && (
            <div className="flex flex-col items-center justify-center gap-4" style={{ minHeight: "calc(100vh - 500px)", maxHeight: "60vh" }}>
              <div className="relative">
                <LoadingSpinner />
                <div className="absolute inset-0 bg-gradient-to-r from-cyber-purple to-electric-blue rounded-full blur-xl opacity-20 animate-pulse" />
              </div>
              <p className="text-muted-foreground animate-pulse">Analyzing research papers...</p>
            </div>
          )}

          {/* Error Message */}
          {store.error && (
            <Card className="p-6 bg-destructive/10 border-destructive/20 backdrop-blur-sm">
              <div className="flex items-center gap-3">
                <div className="w-5 h-5 rounded-full bg-destructive flex items-center justify-center">
                  <span className="text-destructive-foreground text-xs font-bold">!</span>
                </div>
                <span className="text-destructive font-medium">{store.error}</span>
              </div>
            </Card>
          )}

          {/* Results Section with placeholder height when no results */}
          {!store.isLoading && !store.results.length && store.hasSearched && (
            <div className="flex flex-col items-center justify-center gap-4 text-muted-foreground" style={{ minHeight: "calc(100vh - 500px)", maxHeight: "60vh" }}>
              <div className="w-16 h-16 rounded-full bg-muted/20 flex items-center justify-center">
                <span className="text-2xl">🔍</span>
              </div>
              <p className="text-lg">No research papers found</p>
              <p className="text-sm opacity-70">Try adjusting your search terms or filters</p>
            </div>
          )}

          {/* Results Section */}
          {store.results.length > 0 && (
            <div className="space-y-8">
              <div className="flex items-center gap-3">
                <h2 className="text-foreground">Research Results</h2>
                <div className="h-px flex-1 bg-gradient-to-r from-border to-transparent" />
                <span className="text-sm text-muted-foreground bg-muted/20 px-3 py-1 rounded-full">
                  {store.results.length} papers found
                </span>
              </div>
              <div className="grid gap-6">
                {store.results.map((result, index) => (
                  <Card 
                    key={result.paper_id || (result.url + index)} 
                    className="group p-6 cursor-pointer hover:shadow-2xl hover:shadow-cyber-purple/10 transition-all duration-300 flex flex-col bg-card/60 backdrop-blur-sm border-border/50 hover:border-primary/30 relative overflow-hidden"
                    onClick={() => window.open(result.url, '_blank')}
                  >
                    {/* Hover gradient effect */}
                    <div className="absolute inset-0 bg-gradient-to-r from-electric-blue/5 via-cyber-blue/5 to-electric-blue/5 opacity-0 group-hover:opacity-100 transition-opacity duration-300" />
                    
                    <div className="relative z-10">
                      <h3 className="text-lg font-nunito-sans font-semibold mb-4 text-foreground group-hover:text-primary transition-colors leading-tight">
                        {result.title}
                      </h3>
                      
                      <div className="mb-4 text-sm space-y-2">
                        <div className="flex items-center gap-2">
                          <span className="text-muted-foreground">Authors:</span>
                          <span className="text-foreground font-medium">{result.authors.join(', ')}</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <span className="text-muted-foreground">Category:</span>
                          <div className="flex flex-wrap gap-1">
                            {result.categories.map((cat, idx) => (
                              <span key={idx} className="bg-primary/10 text-primary px-2 py-1 rounded text-xs font-medium">
                                {categoryMap.get(cat) || cat}
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                      
                      <div className="prose prose-sm max-w-none text-muted-foreground line-clamp-3 mb-4 flex-grow">
                        <ReactMarkdown>{result.abstract}</ReactMarkdown>
                      </div>
                      
                      <div className="flex items-center justify-between pt-4 border-t border-border/30">
                        <div className="flex items-center gap-4 text-xs text-muted-foreground">
                          <span className="flex items-center gap-1">
                            📅 {result.pub_date_year_month}
                          </span>
                          <span className="flex items-center gap-1">
                            📊 {result.citation_count} citations
                          </span>
                        </div>
                        <div className="text-xs text-primary group-hover:text-primary/80 transition-colors">
                          Click to view paper →
                        </div>
                      </div>
                    </div>
                  </Card>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
});