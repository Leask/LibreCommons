import React from 'react'
import { cn } from '@/lib/utils'

interface AvatarProps {
  variant: 'user' | 'agent'
  size?: 'sm' | 'md' | 'lg'
  className?: string
}

export function Avatar({ variant, size = 'md', className }: AvatarProps) {
  const sizeClasses = {
    sm: 'w-9 h-9',
    md: 'w-12 h-12',
    lg: 'w-14 h-14'
  }

  if (variant === 'user') {
    return (
      <div className={ cn(
        'rounded-full bg-gradient-to-br from-orange-400 to-pink-500 flex items-center justify-center shadow-lg border-2 border-orange-300/50',
        sizeClasses[size],
        className
      ) }>
        {/* Cute cat emoji */ }
        <span className="text-2xl">😺</span>
      </div>
    )
  }

  return (
    <div className={ cn(
      'rounded-full bg-gradient-to-br from-cyan-400 to-blue-600 flex items-center justify-center shadow-lg border-2 border-cyan-300/50',
      sizeClasses[size],
      className
    ) }>
      {/* Cute robot emoji */ }
      <span className="text-2xl">🤖</span>
    </div>
  )
}
