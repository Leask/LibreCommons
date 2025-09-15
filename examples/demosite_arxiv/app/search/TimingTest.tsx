'use client'

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'

// 測試用的消息類型
interface TestMessage {
  id: string
  content: string
  timestamp: number
  hasImage?: boolean
}

// 時機測試組件：驗證滾動觸發時機
export default observer(function TimingTest() {
  const store = useLocalObservable(() => ({
    messages: [] as TestMessage[],
    scrollLogs: [] as string[]
  }))

  const endRef = useRef<HTMLDivElement | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  
  // 添加日誌
  const addLog = (message: string) => {
    const timestamp = new Date().toLocaleTimeString()
    const logMessage = `[${timestamp}] ${message}`
    console.log(logMessage)
    store.scrollLogs.push(logMessage)
    // 只保留最近20條日誌
    if (store.scrollLogs.length > 20) {
      store.scrollLogs.shift()
    }
  }

  // 基礎滾動函數
  const scrollToBottom = () => {
    addLog('🔄 scrollToBottom called')
    if (endRef.current) {
      addLog('📍 Scrolling to element')
      endRef.current.scrollIntoView({ behavior: 'smooth' })
      
      // 檢查滾動是否成功
      setTimeout(() => {
        const container = scrollContainerRef.current
        if (container) {
          const isAtBottom = Math.abs(container.scrollHeight - container.scrollTop - container.clientHeight) < 5
          addLog(`📊 Scroll result: ${isAtBottom ? '✅ 成功滾動到底部' : '❌ 未滾動到底部'}`)
        }
      }, 100)
    } else {
      addLog('❌ endRef.current is null')
    }
  }

  // 增強版滾動函數
  const scrollToBottomWithDelay = useCallback((delay: number = 100) => {
    addLog(`⏰ scrollToBottomWithDelay called with delay: ${delay}ms`)
    setTimeout(() => {
      addLog(`⏰ setTimeout ${delay}ms completed`)
      requestAnimationFrame(() => {
        addLog('🎨 requestAnimationFrame executed')
        scrollToBottom()
      })
    }, delay)
  }, [])

  // 添加帶圖片的測試消息
  const addMessageWithImage = () => {
    const newMessage: TestMessage = {
      id: `msg-${Date.now()}`,
      content: `帶圖片的測試消息 ${store.messages.length + 1}`,
      timestamp: Date.now(),
      hasImage: true
    }
    addLog(`➕ Adding message with image: ${newMessage.id}`)
    store.messages.push(newMessage)
  }

  // 添加普通測試消息
  const addSimpleMessage = () => {
    const newMessage: TestMessage = {
      id: `msg-${Date.now()}`,
      content: `普通測試消息 ${store.messages.length + 1}`,
      timestamp: Date.now(),
      hasImage: false
    }
    addLog(`➕ Adding simple message: ${newMessage.id}`)
    store.messages.push(newMessage)
  }

  // 清空消息
  const clearMessages = () => {
    addLog('🗑️ Clearing all messages')
    store.messages.length = 0
    store.scrollLogs.length = 0
  }

  // 測試不同的滾動時機
  const testImmediateScroll = () => {
    addLog('🧪 Testing immediate scroll')
    addSimpleMessage()
    // 立即滾動
    setTimeout(() => scrollToBottom(), 0)
  }

  const testDelayedScroll = () => {
    addLog('🧪 Testing delayed scroll')
    addMessageWithImage()
    // 延遲滾動
    scrollToBottomWithDelay(200)
  }

  const testMultipleMessages = () => {
    addLog('🧪 Testing multiple messages')
    for (let i = 0; i < 3; i++) {
      setTimeout(() => {
        addSimpleMessage()
      }, i * 100)
    }
  }

  // 監聽消息變化
  useEffect(() => {
    addLog(`📊 Messages changed, count: ${store.messages.length}`)
  }, [store.messages.length])

  // 滾動效果監聽
  useLayoutEffect(() => {
    addLog(`🎯 useLayoutEffect triggered, messages count: ${store.messages.length}`)
    if (store.messages.length > 0) {
      addLog('🎯 Triggering scroll with delay...')
      scrollToBottomWithDelay(150)
    }
  }, [store.messages.length, scrollToBottomWithDelay])

  // 監聽容器滾動
  useEffect(() => {
    const container = scrollContainerRef.current
    if (container) {
      const handleScroll = () => {
        const scrollTop = container.scrollTop
        const scrollHeight = container.scrollHeight
        const clientHeight = container.clientHeight
        const isAtBottom = Math.abs(scrollHeight - scrollTop - clientHeight) < 5
        
        addLog(`📜 Scroll: top=${Math.round(scrollTop)}, height=${scrollHeight}, client=${clientHeight}, atBottom=${isAtBottom}`)
      }
      container.addEventListener('scroll', handleScroll)
      return () => container.removeEventListener('scroll', handleScroll)
    }
  }, [])

  return (
    <div className="p-8 max-w-6xl mx-auto">
      <h1 className="text-2xl font-bold mb-6">滾動時機調試測試</h1>
      
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 左側：控制面板 */}
        <Card className="p-4">
          <h2 className="text-lg font-semibold mb-4">測試控制</h2>
          <div className="space-y-2">
            <Button onClick={addSimpleMessage} variant="default" className="w-full">
              添加普通消息
            </Button>
            <Button onClick={addMessageWithImage} variant="default" className="w-full">
              添加帶圖片消息
            </Button>
            <Button onClick={testImmediateScroll} variant="secondary" className="w-full">
              測試立即滾動
            </Button>
            <Button onClick={testDelayedScroll} variant="secondary" className="w-full">
              測試延遲滾動
            </Button>
            <Button onClick={testMultipleMessages} variant="secondary" className="w-full">
              測試多條消息
            </Button>
            <Button onClick={clearMessages} variant="outline" className="w-full">
              清空所有內容
            </Button>
          </div>
          
          <div className="mt-4 text-sm text-gray-600">
            <p>消息數量: {store.messages.length}</p>
            <p>日誌數量: {store.scrollLogs.length}</p>
          </div>
        </Card>

        {/* 右側：消息容器 */}
        <Card className="p-4">
          <h2 className="text-lg font-semibold mb-4">消息列表</h2>
          <div 
            ref={scrollContainerRef}
            className="h-96 overflow-y-auto border rounded-lg p-4 bg-gray-50"
          >
            {store.messages.map((message, index) => (
              <div key={message.id} className="mb-4 p-3 bg-white rounded shadow-sm">
                <div className="font-medium">消息 {index + 1}</div>
                <div className="text-sm text-gray-600">{message.content}</div>
                <div className="text-xs text-gray-400">
                  ID: {message.id} | 時間: {new Date(message.timestamp).toLocaleTimeString()}
                </div>
                {message.hasImage && (
                  <div className="mt-2 p-2 bg-blue-100 rounded text-xs">
                    📷 模擬圖片加載中...
                  </div>
                )}
              </div>
            ))}
            
            {/* 滾動錨點 */}
            <div 
              ref={endRef}
              className="h-1 bg-red-500"
              style={{ minHeight: '4px' }}
            >
              <div className="text-xs text-red-500 font-bold">滾動錨點</div>
            </div>
          </div>
        </Card>
      </div>

      {/* 底部：日誌面板 */}
      <Card className="p-4 mt-6">
        <h3 className="font-semibold mb-2">滾動日誌</h3>
        <div className="h-48 overflow-y-auto bg-black text-green-400 p-3 rounded font-mono text-xs">
          {store.scrollLogs.length === 0 ? (
            <div className="text-gray-500">點擊上方按鈕開始測試...</div>
          ) : (
            store.scrollLogs.map((log, index) => (
              <div key={index} className="mb-1">{log}</div>
            ))
          )}
        </div>
      </Card>
    </div>
  )
})
