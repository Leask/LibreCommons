import AgentClient from './search/AgentClient'
import { SidebarProvider } from '@/components/ui/sidebar'

export default function HomePage() {
  return (
    <SidebarProvider className="min-h-screen bg-[#171E1C]">
      <AgentClient />
    </SidebarProvider>
  )
}
