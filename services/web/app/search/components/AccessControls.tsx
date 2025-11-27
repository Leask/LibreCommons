import React from 'react'
import { SidebarGroup, SidebarGroupLabel, SidebarGroupContent, SidebarMenu, SidebarMenuItem, SidebarMenuButton } from '@/components/ui/sidebar'
import { KeyRound, Trash2 } from 'lucide-react'

export default function AccessControls({
  openApiKeyDialog,
  handleClearStoredKeys,
}: {
  openApiKeyDialog: () => void
  handleClearStoredKeys: () => void
}) {
  return (
    <SidebarGroup className="mt-auto">
      <SidebarGroupLabel>Access</SidebarGroupLabel>
      <SidebarGroupContent>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton asChild>
              <button
                type="button"
                className="text-default-base flex w-full items-center gap-2"
                onClick={ openApiKeyDialog }
              >
                <KeyRound className="h-4 w-4 text-default-base" />
                <span className="flex-1 truncate text-default-base">Bring your own key</span>
              </button>
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton asChild>
              <button
                type="button"
                className="text-default-base flex w-full items-center gap-2"
                onClick={ handleClearStoredKeys }
              >
                <Trash2 className="h-4 w-4 text-default-base" />
                <span className="flex-1 truncate text-default-base">Clear stored keys</span>
              </button>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarGroupContent>
    </SidebarGroup>
  )
}

