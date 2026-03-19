import { useEffect } from 'react'

export function useWelcomeInputFocus(
  showWelcomeScreen: boolean,
  textareaRef: React.RefObject<HTMLTextAreaElement | null>,
  setIsInputFocused: (focused: boolean) => void,
) {
  useEffect(() => {
    if (!showWelcomeScreen) return
    const textarea = textareaRef.current
    if (!textarea) return
    const frame = requestAnimationFrame(() => {
      textarea.focus()
      setIsInputFocused(true)
    })
    return () => cancelAnimationFrame(frame)
  }, [showWelcomeScreen, textareaRef, setIsInputFocused])
}

