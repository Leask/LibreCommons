import React from 'react'
import { cn } from '@/lib/utils'

interface AvatarProps {
  variant: 'user' | 'agent'
  size?: 'sm' | 'md' | 'lg'
  className?: string
}

export function Avatar({ variant, size = 'md', className }: AvatarProps) {
  const sizeClasses = {
    sm: 'w-8 h-8',
    md: 'w-10 h-10',
    lg: 'w-12 h-12'
  }

  if (variant === 'user') {
    return (
      <div className={cn(
        'rounded-full bg-gradient-to-br from-orange-400 to-pink-500 flex items-center justify-center shadow-lg border-2 border-orange-300/50',
        sizeClasses[size],
        className
      )}>
        {/* Cat head icon */}
        <svg
          viewBox="0 0 24 24"
          fill="currentColor"
          className="w-5/6 h-5/6 text-white"
        >
          <path d="M12 2C8.5 2 6 4.5 6 8c0 1.5.5 2.8 1.2 3.8-.7.2-1.2.8-1.2 1.5v2c0 .8.7 1.5 1.5 1.5h1c.3 0 .5-.2.5-.5s-.2-.5-.5-.5h-1c-.3 0-.5-.2-.5-.5v-2c0-.3.2-.5.5-.5.8 0 1.5-.7 1.5-1.5 0-.3-.1-.6-.2-.9.4-.3.8-.6 1.2-.9.2.1.4.1.6.1s.4 0 .6-.1c.4.3.8.6 1.2.9-.1.3-.2.6-.2.9 0 .8.7 1.5 1.5 1.5.3 0 .5.2.5.5v2c0 .3-.2.5-.5.5h-1c-.3 0-.5.2-.5.5s.2.5.5.5h1c.8 0 1.5-.7 1.5-1.5v-2c0-.7-.5-1.3-1.2-1.5.7-1 1.2-2.3 1.2-3.8 0-3.5-2.5-6-6-6z"/>
          <circle cx="9" cy="8" r="1" fill="white"/>
          <circle cx="15" cy="8" r="1" fill="white"/>
          <path d="M9 11c.6 0 1-.4 1-1s-.4-1-1-1-1 .4-1 1 .4 1 1 1z" fill="white"/>
          <path d="M15 11c.6 0 1-.4 1-1s-.4-1-1-1-1 .4-1 1 .4 1 1 1z" fill="white"/>
          <path d="M12 13c-1.1 0-2-.9-2-2h4c0 1.1-.9 2-2 2z" fill="white"/>
        </svg>
      </div>
    )
  }

  return (
    <div className={cn(
      'rounded-full bg-gradient-to-br from-cyan-400 to-blue-600 flex items-center justify-center shadow-lg border-2 border-cyan-300/50',
      sizeClasses[size],
      className
    )}>
      {/* Robot head icon */}
      <svg
        viewBox="0 0 24 24"
        fill="currentColor"
        className="w-5/6 h-5/6 text-white"
      >
        <path d="M12 2C8.7 2 6 4.7 6 8v6c0 1.1.9 2 2 2h1v2c0 .6.4 1 1 1h4c.6 0 1-.4 1-1v-2h1c1.1 0 2-.9 2-2V8c0-3.3-2.7-6-6-6zM8 8c0-2.2 1.8-4 4-4s4 1.8 4 4v6H8V8zm4 8c-.6 0-1-.4-1-1s.4-1 1-1 1 .4 1 1-.4 1-1 1z"/>
        <circle cx="9" cy="8" r="1" fill="white"/>
        <circle cx="15" cy="8" r="1" fill="white"/>
        <rect x="10" y="10" width="4" height="2" rx="1" fill="white"/>
      </svg>
    </div>
  )
}
