import { Metadata } from 'next'
import AgentClient from './AgentClient'

export const metadata: Metadata = {
  title: 'Agent',
}

export default function AgentPage() {
  return (
    <div className="min-h-screen bg-gradient-to-br from-pure-black via-dark-gray to-pure-black">
      <div className="container mx-auto px-4 py-10">
        <div className="mb-6">
          <h1 className="text-foreground">AI Agent</h1>
          <p className="text-muted-foreground">Chat with an assistant to search and retrieve arXiv information.</p>
        </div>
        <AgentClient />
      </div>
    </div>
  )
}
