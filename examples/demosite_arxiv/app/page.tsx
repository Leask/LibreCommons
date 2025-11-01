import AgentClient from './search/AgentClient'
import { SidebarProvider } from '@/components/ui/sidebar'

export default function HomePage() {
  return (
    <SidebarProvider className="theme-page-surface min-h-screen">
      <AgentClient />
    </SidebarProvider>
  )
}
