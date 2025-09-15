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
}

// 測試組件：驗證滾動邏輯是否生效
export default observer(function ScrollTest() {
  const store = useLocalObservable(() => ({
    messages: [] as TestMessage[],
    testMode: 'logic' as 'logic' | 'timing'
  }))

  const endRef = useRef<HTMLDivElement | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  
  // 基礎滾動函數
  const scrollToBottom = () => {
    console.log('🔄 scrollToBottom called')
    if (endRef.current) {
      console.log('📍 Scrolling to element:', endRef.current)
      endRef.current.scrollIntoView({ behavior: 'smooth' })
    } else {
      console.log('❌ endRef.current is null')
    }
  }

  // 增強版滾動函數
  const scrollToBottomWithDelay = useCallback((delay: number = 100) => {
    console.log(`⏰ scrollToBottomWithDelay called with delay: ${delay}ms`)
    setTimeout(() => {
      console.log(`⏰ setTimeout ${delay}ms completed`)
      requestAnimationFrame(() => {
        console.log('🎨 requestAnimationFrame executed')
        scrollToBottom()
      })
    }, delay)
  }, [])

  // 添加測試消息
  const addTestMessage = () => {
    const newMessage: TestMessage = {
      id: `msg-${Date.now()}`,
      content: `Test message ${store.messages.length + 1} - ${new Date().toLocaleTimeString()}`,
      timestamp: Date.now()
    }
    console.log('➕ Adding message:', newMessage)
    store.messages.push(newMessage)
  }

  // 清空消息
  const clearMessages = () => {
    console.log('🗑️ Clearing all messages')
    store.messages.length = 0
  }

  // 測試滾動邏輯
  const testScrollLogic = () => {
    console.log('🧪 Testing scroll logic...')
    scrollToBottom()
  }

  // 測試滾動時機
  const testScrollTiming = () => {
    console.log('🧪 Testing scroll timing...')
    addTestMessage()
  }

  // 監聽消息變化
  useEffect(() => {
    console.log('📊 Messages changed, count:', store.messages.length)
  }, [store.messages.length])

  // 滾動效果監聽
  useLayoutEffect(() => {
    console.log('🎯 useLayoutEffect triggered, messages count:', store.messages.length)
    if (store.messages.length > 0) {
      console.log('🎯 Triggering scroll with delay...')
      scrollToBottomWithDelay(150)
    }
  }, [store.messages.length, scrollToBottomWithDelay])

  // 監聽容器滾動
  useEffect(() => {
    const container = scrollContainerRef.current
    if (container) {
      const handleScroll = () => {
        console.log('📜 Container scrolled, scrollTop:', container.scrollTop, 'scrollHeight:', container.scrollHeight)
      }
      container.addEventListener('scroll', handleScroll)
      return () => container.removeEventListener('scroll', handleScroll)
    }
  }, [])

  return (
    <div className="p-8 max-w-4xl mx-auto">
      <h1 className="text-2xl font-bold mb-6">滾動調試測試</h1>
      
      {/* 控制面板 */}
      <Card className="p-4 mb-6">
        <div className="flex gap-4 mb-4">
          <Button onClick={addTestMessage} variant="default">
            添加測試消息
          </Button>
          <Button onClick={clearMessages} variant="outline">
            清空消息
          </Button>
          <Button onClick={testScrollLogic} variant="secondary">
            測試滾動邏輯
          </Button>
          <Button onClick={testScrollTiming} variant="secondary">
            測試滾動時機
          </Button>
        </div>
        
        <div className="text-sm text-gray-600">
          <p>消息數量: {store.messages.length}</p>
          <p>測試模式: {store.testMode}</p>
          <p>請打開瀏覽器控制台查看詳細日誌</p>
        </div>
      </Card>

      {/* 消息容器 */}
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

      {/* 調試信息 */}
      <Card className="p-4 mt-4">
        <h3 className="font-semibold mb-2">調試信息</h3>
        <div className="text-sm space-y-1">
          <p>endRef.current: {endRef.current ? '✅ 已設置' : '❌ 未設置'}</p>
          <p>scrollContainerRef.current: {scrollContainerRef.current ? '✅ 已設置' : '❌ 未設置'}</p>
          <p>容器高度: {scrollContainerRef.current?.clientHeight || 'N/A'}px</p>
          <p>容器滾動高度: {scrollContainerRef.current?.scrollHeight || 'N/A'}px</p>
          <p>容器滾動位置: {scrollContainerRef.current?.scrollTop || 'N/A'}px</p>
        </div>
      </Card>
    </div>
  )
})
