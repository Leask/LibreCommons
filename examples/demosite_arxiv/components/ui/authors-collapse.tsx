import { useState } from 'react'

type AuthorsCollapseProps = {
  line: string
  onExpand?: () => void
}

/**
 * Renders a truncated authors line with a "Show all" button.
 * For now the expanded content is hard-coded; replace once the API is available.
 */
export function AuthorsCollapse({ line, onExpand }: AuthorsCollapseProps) {
  const [expanded, setExpanded] = useState(false)

  const handleExpand = () => {
    setExpanded(true)
    onExpand?.()
  }

  if (expanded) {
    return <p>Authors: A, B, C, D, E</p>
  }

  const prefix = line.replace(/\s*\.\.\.\s*$/, '')

  return (
    <p>
      {prefix}
      {' '}
      <button
        type="button"
        className="text-brand-accent hover:underline focus:outline-none"
        onClick={handleExpand}
      >
        Show all
      </button>
    </p>
  )
}

