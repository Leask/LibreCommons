import { Metadata } from 'next'
import AgentClient from './search/AgentClient'
import { SidebarProvider } from '@/components/ui/sidebar'

export const metadata: Metadata = {
  title: 'Research Assistant | II-Commons',
}

export default function HomePage() {
  return (
    <SidebarProvider className="min-h-screen bg-[#171E1C]">
      <AgentClient />
    </SidebarProvider>
  )
}
