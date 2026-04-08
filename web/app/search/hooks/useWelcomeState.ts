import { useMemo } from 'react'

export function useWelcomeState(params: {
  historyLoading: boolean
  messagesLength: number
  inputValue: string
  presetQuestions: string[]
}) {
  const { historyLoading, messagesLength, inputValue, presetQuestions } = params
  const isInitialLoading = historyLoading && messagesLength === 0
  const showWelcomeScreen = !historyLoading && messagesLength === 0
  const activePresetQuestions = useMemo(() => presetQuestions.slice(0, 3), [presetQuestions])
  const showPresetQuestions = showWelcomeScreen && inputValue.trim().length === 0
  const placeholderText = 'Ask me anything about research papers...'
  return { isInitialLoading, showWelcomeScreen, activePresetQuestions, showPresetQuestions, placeholderText }
}

