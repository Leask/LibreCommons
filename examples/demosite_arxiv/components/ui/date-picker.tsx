'use client'

import * as React from 'react'
import { format } from 'date-fns'
import { Calendar as CalendarIcon } from 'lucide-react'

import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
// import { Calendar } from '@/components/ui/calendar'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
import { ChevronLeft, ChevronRight } from 'lucide-react'

export function DatePicker({
  date,
  setDate,
  className,
}: {
  date?: Date
  setDate: (date?: Date) => void
  className?: string
}) {
  const [currentYear, setCurrentYear] = React.useState(
    date ? date.getFullYear() : new Date().getFullYear()
  )

  const handleMonthSelect = (month: number) => {
    const newDate = new Date(currentYear, month)
    setDate(newDate)
  }

  const handleClear = () => {
    setDate(undefined)
  }

  return (
    <div className={cn('grid gap-2', className)}>
      <Popover>
        <PopoverTrigger asChild>
          <Button
            variant={'outline'}
            className={cn(
              'w-[240px] justify-start text-left font-normal',
              !date && 'text-muted-foreground'
            )}
          >
            <CalendarIcon className="mr-2 h-4 w-4" />
            {date ? format(date, 'yyyy-MM') : <span>Pick a month</span>}
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-auto p-0" align="start">
          <div className="p-4">
            <div className="flex items-center justify-between mb-4">
              <Button
                variant="outline"
                size="icon"
                onClick={() => setCurrentYear(currentYear - 1)}
              >
                <ChevronLeft className="h-4 w-4" />
              </Button>
              <div className="font-medium">{currentYear}</div>
              <Button
                variant="outline"
                size="icon"
                onClick={() => setCurrentYear(currentYear + 1)}
              >
                <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
            <div className="grid grid-cols-3 gap-2">
              {Array.from({ length: 12 }).map((_, i) => (
                <Button
                  key={i}
                  variant={
                    date &&
                    date.getFullYear() === currentYear &&
                    date.getMonth() === i
                      ? 'default'
                      : 'outline'
                  }
                  onClick={() => handleMonthSelect(i)}
                >
                  {format(new Date(currentYear, i), 'MMM')}
                </Button>
              ))}
            </div>
            {date && (
              <div className="mt-4 flex justify-center">
                <Button variant="outline" onClick={handleClear}>
                  Clear
                </Button>
              </div>
            )}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  )
}