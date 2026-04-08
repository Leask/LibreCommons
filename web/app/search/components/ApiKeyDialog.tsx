import React from 'react'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

export default function ApiKeyDialog({
  open,
  onOpenChange,
  apiKeyDraft,
  setApiKeyDraft,
  onSave,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  apiKeyDraft: string
  setApiKeyDraft: (v: string) => void
  onSave: () => void
}) {
  return (
    <Dialog open={ open } onOpenChange={ onOpenChange }>
      <DialogContent className="border border-border/60 bg-card">
        <DialogHeader>
          <DialogTitle>Bring your own key</DialogTitle>
          <DialogDescription className="dark:text-[#B3B3B3]">
            Please paste your Gemini API key here. We will store it only in this browser and ensure it is not shared with anyone.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2">
          <label
            className="text-xs font-semibold uppercase tracking-wide"
            htmlFor="api-key-input"
          >
            Gemini API key
          </label>
          <Input
            id="api-key-input"
            type="password"
            value={ apiKeyDraft }
            onChange={ (event) => setApiKeyDraft(event.target.value) }
            placeholder="Paste your API key"
            className="border-border/40 bg-card focus-visible:ring-[hsl(var(--ring))] dark:placeholder:text-[#B3B3B3]"
          />
        </div>
        <DialogFooter>
          <DialogClose asChild>
            <Button
              type="button"
              variant="ghost"
              className="border border-transparent text-foreground hover:border-border/30 hover:bg-transparent hover:text-foreground/70"
            >
              Cancel
            </Button>
          </DialogClose>
          <Button
            type="button"
            onClick={ onSave }
            className="bg-brand-accent text-background hover:bg-brand-accent/90"
          >
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

