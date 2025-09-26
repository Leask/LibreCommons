import { Metadata } from 'next'
import AgentClient from './search/AgentClient'
import { SidebarProvider } from '@/components/ui/sidebar'

export const metadata: Metadata = {
  title: 'Research Assistant - AI-powered arXiv paper analysis',
  description: 'Advanced AI-powered arXiv paper analysis and research assistance',
}

export default function HomePage() {
  return (
    <div className="min-h-screen relative overflow-hidden bg-[#171E1C]">
      <div className="relative container mx-auto px-4">
        <SidebarProvider>
          <AgentClient />
        </SidebarProvider>
      </div>
    </div>
  )
}