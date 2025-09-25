import { Metadata } from 'next'
import Image from 'next/image'
import Link from 'next/link'
import AgentClient from './search/AgentClient'

export const metadata: Metadata = {
  title: 'Research Assistant - AI-powered arXiv paper analysis',
  description: 'Advanced AI-powered arXiv paper analysis and research assistance',
}

export default function HomePage() {
  return (
    <div className="min-h-screen relative overflow-hidden">
      {/* Enhanced sci-fi background */ }
      <div className="absolute inset-0 bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900"></div>
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top_left,_var(--tw-gradient-stops))] from-cyan-500/30 via-transparent to-transparent"></div>
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_bottom_right,_var(--tw-gradient-stops))] from-purple-500/30 via-transparent to-transparent"></div>

      {/* Animated particles effect */ }
      <div className="absolute inset-0">
        <div className="absolute top-20 left-20 w-2 h-2 bg-cyan-400 rounded-full animate-pulse opacity-60"></div>
        <div className="absolute top-40 right-32 w-1 h-1 bg-purple-400 rounded-full animate-pulse opacity-40" style={ { animationDelay: '1s' } }></div>
        <div className="absolute bottom-32 left-1/4 w-1.5 h-1.5 bg-cyan-300 rounded-full animate-pulse opacity-50" style={ { animationDelay: '2s' } }></div>
        <div className="absolute top-1/3 right-1/4 w-1 h-1 bg-purple-300 rounded-full animate-pulse opacity-30" style={ { animationDelay: '0.5s' } }></div>
      </div>

      {/* Grid pattern overlay */ }
      <div className="absolute inset-0 opacity-5">
        <div className="absolute inset-0 bg-[linear-gradient(rgba(0,212,255,0.3)_1px,transparent_1px),linear-gradient(90deg,rgba(0,212,255,0.3)_1px,transparent_1px)] bg-[size:50px_50px]"></div>
      </div>

      <div className="relative container mx-auto px-4 py-10">
        <div className="mb-8">
          <div className="flex flex-col gap-6">
            <div className="flex items-center gap-6">
              <div className="flex items-center gap-4">
                <div className="relative">
                  <Image
                    src="/Sky-Logo-icon-only.webp"
                    alt="Research Assistant Logo"
                    width={ 64 }
                    height={ 64 }
                    className="w-16 h-16 object-contain"
                  />
                </div>

                <div className="flex flex-col">
                  <h1 className="text-4xl font-bold bg-gradient-to-r from-cyan-400 via-purple-400 to-cyan-400 bg-clip-text text-transparent">
                    Research Assistant
                  </h1>
                  <p className="text-lg text-muted-foreground mt-1">
                    Advanced AI-powered arXiv paper analysis
                  </p>
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3 text-sm">
              <Link
                href="/"
                className="px-3 py-1.5 rounded-full border border-cyan-400/60 bg-cyan-500/10 text-cyan-100 shadow-lg shadow-cyan-500/20"
              >
                arXiv Agent
              </Link>
              <Link
                href="/pubmed"
                className="px-3 py-1.5 rounded-full border border-transparent text-muted-foreground hover:border-emerald-400/40 hover:text-emerald-200 transition"
              >
                PubMed Agent
              </Link>
            </div>
          </div>
        </div>

        <AgentClient />
      </div>

      {/* Footer */}
      <footer className="relative mt-16 border-t border-cyan-500/20 bg-slate-900/50 backdrop-blur-sm">
        <div className="container mx-auto px-4 py-6">
          <div className="flex flex-col sm:flex-row justify-between items-center gap-4">
            {/* Left side - Copyright */}
            <div className="text-sm text-muted-foreground">
              Copyright © 2025 L42 Ltd. All rights reserved.
            </div>
            
            {/* Right side - Links */}
            <div className="flex items-center gap-6 text-sm">
              <a 
                href="https://ii.inc/web/privacy-policy" 
                target="_blank" 
                rel="noopener noreferrer"
                className="text-cyan-400 hover:text-cyan-300 transition-colors duration-200"
              >
                Privacy Policy
              </a>
              <span className="text-muted-foreground">|</span>
              <a 
                href="https://ii.inc/web/terms-and-conditions" 
                target="_blank" 
                rel="noopener noreferrer"
                className="text-cyan-400 hover:text-cyan-300 transition-colors duration-200"
              >
                Terms and Conditions
              </a>
              <span className="text-muted-foreground">|</span>
              <a 
                href="https://ii.inc/web/use-of-cookies" 
                target="_blank" 
                rel="noopener noreferrer"
                className="text-cyan-400 hover:text-cyan-300 transition-colors duration-200"
              >
                Use of Cookies
              </a>
            </div>
          </div>
        </div>
      </footer>
    </div>
  )
}