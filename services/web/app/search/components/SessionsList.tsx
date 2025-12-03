import React from 'react'
import { Skeleton } from '@/components/ui/skeleton'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { SidebarGroup, SidebarGroupLabel, SidebarGroupContent, SidebarMenu, SidebarMenuItem, SidebarMenuButton, SidebarMenuAction } from '@/components/ui/sidebar'
import { Trash2 } from 'lucide-react'
import type { SessionItem } from '../types'

export interface SessionsListProps {
  sessionsLoading: boolean
  sessions: SessionItem[]
  currentSessionId: string | null
  selectSession: (sessionId: string) => void
  deleteSession: (sessionId: string) => void
  sessionPendingDelete: string | null
  setSessionPendingDelete: (id: string | null) => void
  sessionButtonClass: string
  label?: string
}

/**
 * Renders the sidebar list of recent conversations with delete controls.
 * Functionality mirrors the original sessions mapping, including skeletons,
 * active highlighting, and confirmation popover for deletion.
 */
export default function SessionsList(props: SessionsListProps) {
  const {
    sessionsLoading,
    sessions,
    currentSessionId,
    selectSession,
    deleteSession,
    sessionPendingDelete,
    setSessionPendingDelete,
    sessionButtonClass,
    label,
  } = props

  return (
    <SidebarGroup className="min-h-0">
      {label ? (
        <SidebarGroupLabel className="text-default-subtle">{label}</SidebarGroupLabel>
      ) : null}
      <SidebarGroupContent className='overflow-auto'>
        {sessionsLoading ? (
          <div className="space-y-2.5">
            {[0, 1, 2].map(index => (
              <Skeleton key={`session-skeleton-${index}`} className="h-9 w-full rounded-lg bg-foreground/10" />
            ))}
          </div>
        ) : sessions.length > 0 ? (
          <SidebarMenu>
            {sessions.map((session) => {
              const sessionLabel = session.name || `Chat ${session.id.slice(0, 4)}`
              return (
                <SidebarMenuItem key={session.id}>
                  <SidebarMenuButton
                    asChild
                    isActive={currentSessionId === session.id}
                    tooltip={sessionLabel}
                    className={sessionButtonClass}
                  >
                    <button
                      type="button"
                      onClick={() => selectSession(session.id)}
                      className="flex w-full items-center gap-2 rounded-lg px-2 py-2 transition-colors data-[active=true]:bg-default-active data-[active=true]:hover:bg-default-active"
                      title={sessionLabel}
                    >
                      <span className="flex-1 truncate" title={sessionLabel}>{sessionLabel}</span>
                    </button>
                  </SidebarMenuButton>
                  <Popover
                    open={sessionPendingDelete === session.id}
                    onOpenChange={(open) => {
                      setSessionPendingDelete(open ? session.id : null)
                    }}
                  >
                    <PopoverTrigger asChild>
                      <SidebarMenuAction asChild showOnHover className="group/menu-action text-default-base transition-colors group-focus-within/menu-item:opacity-0 data-[state=open]:opacity-100">
                        <button
                          type="button"
                          onClick={(event) => event.stopPropagation()}
                          aria-label={`Delete ${sessionLabel}`}
                        >
                          <Trash2 className="h-4 w-4 text-default-base transition-colors hover:text-red-400 group-hover/menu-action:!text-red-400" />
                        </button>
                      </SidebarMenuAction>
                    </PopoverTrigger>
                    <PopoverContent side="right" align="center" sideOffset={12} className="w-60 space-y-3 border border-border/60 bg-card/80 p-3 text-foreground shadow-xl">
                      <div className="space-y-1">
                        <p className="text-sm font-semibold text-default-base">Delete this conversation?</p>
                        <p className="text-xs text-foreground">
                          This will remove {sessionLabel} from your history. This action cannot be undone.
                        </p>
                      </div>
                      <div className="flex justify-end gap-2">
                        <button
                          type="button"
                          className="border border-transparent px-2 py-1 text-sm text-foreground hover:border-border/40 hover:bg-transparent"
                          onClick={(event) => {
                            event.stopPropagation()
                            setSessionPendingDelete(null)
                          }}
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          className="bg-destructive text-destructive-foreground px-2 py-1 text-sm"
                          onClick={(event) => {
                            event.stopPropagation()
                            deleteSession(session.id)
                            setSessionPendingDelete(null)
                          }}
                        >
                          Delete
                        </button>
                      </div>
                    </PopoverContent>
                  </Popover>
                </SidebarMenuItem>
              )
            })}
          </SidebarMenu>
        ) : (
          <div className="rounded-md bg-sidebar-accent/10 px-3 py-4 text-xs text-sidebar-foreground/70">
            Start a conversation to see it listed here.
          </div>
        )}
      </SidebarGroupContent>
    </SidebarGroup>
  )
}