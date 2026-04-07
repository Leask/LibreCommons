import React from 'react'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Ellipsis, LayoutDashboard, LogOut } from 'lucide-react'

export default function AccountSection({
  authLoading,
  isAuthenticated,
  userDisplayName,
  userSecondaryText,
  isAccountMenuOpen,
  setIsAccountMenuOpen,
  onGoDashboard,
  onSignOut,
  isSigningOut,
  onLogin,
  accountMenuTriggerRef,
}: {
  authLoading: boolean
  isAuthenticated: boolean
  userDisplayName: string
  userSecondaryText?: string
  isAccountMenuOpen: boolean
  setIsAccountMenuOpen: (open: boolean) => void
  onGoDashboard: () => void
  onSignOut: () => void
  isSigningOut: boolean
  onLogin: () => void
  accountMenuTriggerRef: React.RefObject<HTMLButtonElement | null>
}) {
  if (authLoading) {
    return <Skeleton className="h-12 w-full bg-foreground/10" />
  }

  if (isAuthenticated) {
    return (
      <DropdownMenu open={ isAccountMenuOpen } onOpenChange={ setIsAccountMenuOpen }>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            className="group flex h-12 w-full items-center justify-between gap-3 rounded-lg px-3 text-left text-sm font-medium text-default-base transition-colors hover:bg-foreground/10 hover:text-default-base"
            ref={ accountMenuTriggerRef }
          >
            <span className="flex flex-col text-left">
              <span className="text-sm font-semibold text-default-base">{ userDisplayName }</span>
              { userSecondaryText ? (
                <span className="text-xs text-default-base">{ userSecondaryText }</span>
              ) : null }
            </span>
            <Ellipsis
              className="h-4 w-4 text-brand-accent/40 opacity-0 transition-all duration-150 group-hover:opacity-100 group-hover:text-default-base group-focus-visible:opacity-100 group-focus-visible:text-default-base"
              aria-hidden="true"
            />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent side="right" align="end" className="w-56 border border-border/60 bg-card text-default-base">
          <DropdownMenuItem
            onSelect={ (event) => {
              event.preventDefault()
              setIsAccountMenuOpen(false)
              onGoDashboard()
            } }
            className="flex cursor-pointer items-center gap-2 text-sm text-default-base hover:bg-foreground/10 hover:text-default-base focus:bg-foreground/10 focus:text-default-base"
          >
            <LayoutDashboard className="h-4 w-4 text-default-base" />
            Dashboard
          </DropdownMenuItem>
          <DropdownMenuItem
            onSelect={ (event) => {
              event.preventDefault()
              setIsAccountMenuOpen(false)
              onSignOut()
            } }
            disabled={ isSigningOut }
            className="flex cursor-pointer items-center gap-2 text-sm text-default-base hover:bg-foreground/10 hover:text-default-base focus:bg-foreground/10 focus:text-default-base disabled:cursor-not-allowed disabled:text-default-base/60"
          >
            <LogOut className="h-4 w-4 text-default-base" />
            { isSigningOut ? 'Signing out…' : 'Sign out' }
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    )
  }

  return (
    <Button
      className="h-12 w-full justify-center bg-background border border-brand-accent text-foreground hover:bg-foreground/5 hover:border-brand-accent/80"
      onClick={ onLogin }
    >
      Register / Log in
    </Button>
  )
}

