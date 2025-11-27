import React from 'react'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { Skeleton } from '@/components/ui/skeleton'

export default function InitialLoading() {
  return (
    <div className="flex flex-1 min-h-0 flex-col">
      <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-border/60 bg-background/95 px-4 backdrop-blur">
        <SidebarTrigger className="-ml-1 rounded-lg border border-border/60 text-default-base hover:bg-muted/30 dark:text-[#CFFAFE] dark:hover:text-[#CFFAFE] dark:[&_svg]:text-[#CFFAFE]" />
        <div className="flex min-w-0 flex-1 items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <Skeleton className="h-4 w-32 bg-foreground/10" />
            <Skeleton className="h-3 w-20 bg-foreground/10" />
          </div>
          <Skeleton className="h-8 w-24 bg-foreground/10" />
        </div>
      </div>
      <div className="flex flex-1 min-h-0 flex-col">
        <div className="flex-1 overflow-hidden px-4 py-6">
          <div className="mx-auto w-full max-w-4xl space-y-6">
            { [0, 1, 2].map((index: number) => {
              const isUserPlaceholder = index % 2 === 1
              const bubbleWidths = isUserPlaceholder ? ['w-40', 'w-52'] : ['w-32', 'w-60', 'w-48']
              return (
                <div
                  key={ `loading-msg-${index}` }
                  className={ `flex w-full ${isUserPlaceholder ? 'justify-end' : 'justify-start'}` }
                >
                  <div
                    className={ `flex w-full max-w-3xl flex-col gap-2 ${isUserPlaceholder ? 'items-end text-right' : 'items-start text-left'}` }
                  >
                    { !isUserPlaceholder && (
                      <div className="flex items-center gap-2 text-xs text-muted-foreground">
                        <Skeleton className="h-4 w-4 rounded-full bg-foreground/10" />
                        <Skeleton className="h-3 w-24 bg-foreground/10" />
                      </div>
                    ) }
                    <div
                      className={ `inline-flex w-fit max-w-full ${isUserPlaceholder ? 'bg-card/80' : 'bg-foreground/5'} rounded-2xl px-4 py-3` }
                    >
                      <div className="flex flex-col gap-2">
                        { bubbleWidths.map((width, lineIdx) => (
                          <Skeleton
                            key={ `loading-msg-${index}-line-${lineIdx}` }
                            className={ `h-3 ${isUserPlaceholder ? 'bg-foreground/20' : 'bg-foreground/10'} ${width}` }
                          />
                        )) }
                      </div>
                    </div>
                    <Skeleton className="h-3 w-16 bg-foreground/10" />
                  </div>
                </div>
              )
            }) }
          </div>
        </div>
        <div className={`px-4 pb-4 pt-3`}>
          <div className="mx-auto w-full max-w-4xl">
            <div className="rounded-xl border border-border/60 bg-card/60 p-4">
              <Skeleton className="h-20 w-full bg-foreground/10" />
              <div className="mt-3 flex items-center justify-between">
                <Skeleton className="h-9 w-24 bg-foreground/10" />
                <Skeleton className="h-9 w-16 bg-foreground/10" />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

