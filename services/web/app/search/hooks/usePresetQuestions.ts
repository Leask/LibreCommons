import { useCallback } from 'react'
import { runInAction } from 'mobx'

type StoreShape = {
  input: string
  loading: boolean
}

export function usePresetQuestions(params: {
  store: StoreShape
  textareaRef: React.RefObject<HTMLTextAreaElement | null>
  send: (overrideText?: string) => Promise<void> | void
}) {
  const { store, textareaRef, send } = params

  const handlePresetQuestionSelect = useCallback((question: string) => {
    if (store.loading) return
    runInAction(() => {
      store.input = question
    })
    textareaRef.current?.focus()
    void send(question)
  }, [store, textareaRef, send])

  return { handlePresetQuestionSelect }
}
