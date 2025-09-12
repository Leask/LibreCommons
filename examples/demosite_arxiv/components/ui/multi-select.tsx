"use client"

import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { X } from "lucide-react"

import { cn } from "@/lib/utils"
import {
  // Command,
  CommandGroup,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Command as CommandPrimitive } from "cmdk"
import { Badge } from "@/components/ui/badge"

const multiSelectVariants = cva(
  "flex w-full p-1 min-h-10 items-center justify-between rounded-md border border-input bg-background text-sm ring-offset-background placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 hover:bg-accent hover:text-accent-foreground",
  {
    variants: {
      variant: {
        default:
          "min-h-10",
        secondary:
          "min-h-10",
        destructive:
          "min-h-10",
        ghost: "min-h-10",
        link: "min-h-10",
        outline: "min-h-10",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

interface MultiSelectProps
  extends React.HTMLAttributes<HTMLDivElement>,
    VariantProps<typeof multiSelectVariants> {
  options: {
    value: string
    label: string
    icon?: React.ComponentType<{ className?: string }>
  }[]
  onValueChange: (value: string[]) => void
  defaultValue: string[]
  placeholder?: string
  animation?: number
  maxCount?: number
  asChild?: boolean
  className?: string
}

const MultiSelect = React.forwardRef<
  HTMLDivElement,
  MultiSelectProps
>(
  (
    {
      options,
      onValueChange,
      variant,
      defaultValue = [],
      placeholder = "Select options",
      // animation = 0,
      maxCount = 3,
      // asChild = false,
      className,
      // ...props
    },
    ref
  ) => {
    const [selectedValues, setSelectedValues] =
      React.useState<string[]>(defaultValue)
    const [isPopoverOpen, setIsPopoverOpen] = React.useState(false)
    // const [isAnimating, setIsAnimating] = React.useState(false)
    const containerRef = React.useRef<HTMLDivElement>(null);

    React.useEffect(() => {
      if (JSON.stringify(selectedValues) !== JSON.stringify(defaultValue)) {
        setSelectedValues(defaultValue)
      }
    }, [defaultValue, selectedValues])

    React.useEffect(() => {
        const handleOutsideClick = (event: MouseEvent) => {
            if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
                setIsPopoverOpen(false);
            }
        };

        if (isPopoverOpen) {
            document.addEventListener("mousedown", handleOutsideClick);
        }

        return () => {
            document.removeEventListener("mousedown", handleOutsideClick);
        };
    }, [isPopoverOpen]);

    // const handleInputKeyDown = (
    //   event: React.KeyboardEvent<HTMLInputElement>
    // ) => {
    //   if (event.key === "Enter") {
    //     setIsPopoverOpen(true)
    //   } else if (event.key === "Backspace" && !event.currentTarget.value) {
    //     const newSelectedValues = [...selectedValues]
    //     newSelectedValues.pop()
    //     setSelectedValues(newSelectedValues)
    //     onValueChange(newSelectedValues)
    //   }
    // }

    const toggleOption = (value: string) => {
      const newSelectedValues = selectedValues.includes(value)
        ? selectedValues.filter((v) => v !== value)
        : [...selectedValues, value]
      setSelectedValues(newSelectedValues)
      onValueChange(newSelectedValues)
    }

    const handleClear = () => {
      setSelectedValues([])
      onValueChange([])
    }

    const handleTogglePopover = () => {
      setIsPopoverOpen((prev) => !prev)
    }

    const handleRemove = (value: string) => {
      const newSelectedValues = selectedValues.filter((v) => v !== value)
      setSelectedValues(newSelectedValues)
      onValueChange(newSelectedValues)
    }

    return (
      <CommandPrimitive>
        <div className={cn("w-full relative", className)} ref={containerRef}>
          <div
            ref={ref}
            className={cn(multiSelectVariants({ variant }), "cursor-pointer", "group")}
            onClick={handleTogglePopover}
          >
            <div className="flex items-center gap-1 flex-1">
              {selectedValues.length === 0 && (
                <span className="text-muted-foreground group-hover:text-white">{placeholder}</span>
              )}
              {selectedValues.slice(0, maxCount).map((value) => {
                const option = options.find((o) => o.value === value)
                const Icon = option?.icon
                return (
                  <Badge
                    key={value}
                    variant="secondary"
                    className="mr-1"
                  >
                    {Icon ? <Icon className="mr-2 h-4 w-4" /> : null}
                    {value}
                    <X
                      className="ml-2 h-4 w-4 cursor-pointer"
                      onClick={(e) => {
                        e.stopPropagation()
                        handleRemove(value)
                      }}
                    />
                  </Badge>
                )
              })}
              {selectedValues.length > maxCount && (
                <Badge variant="secondary" className="mr-1">
                  {`+ ${selectedValues.length - maxCount} more`}
                </Badge>
              )}
            </div>
            <div className="flex items-center justify-end">
              {selectedValues.length > 0 && (
                <X
                  className="h-4 w-4 cursor-pointer"
                  onClick={(e) => {
                    e.stopPropagation()
                    handleClear()
                  }}
                />
              )}
            </div>
          </div>
          {isPopoverOpen && (
            <CommandList className="absolute top-full left-0 w-full z-10 mt-1 rounded-md border bg-popover text-popover-foreground shadow-md outline-none animate-in max-h-60 overflow-y-auto">
              <CommandGroup>
                {options.map((option) => {
                  const isSelected = selectedValues.includes(option.value)
                  return (
                    <CommandItem
                      key={option.value}
                      onSelect={() => toggleOption(option.value)}
                      style={{
                        pointerEvents: "auto",
                        opacity: 1,
                      }}
                      className="cursor-pointer"
                    >
                      <div
                        className={cn(
                          "mr-2 flex h-4 w-4 items-center justify-center rounded-sm border border-primary",
                          isSelected
                            ? "bg-primary text-primary-foreground"
                            : "opacity-50 [&_svg]:invisible"
                        )}
                      >
                        <X className={cn("h-4 w-4")} />
                      </div>
                      {option.icon ? (
                        <option.icon className="mr-2 h-4 w-4 text-muted-foreground" />
                      ) : null}
                      <span>{option.label}</span>
                    </CommandItem>
                  )
                })}
              </CommandGroup>
            </CommandList>
          )}
        </div>
      </CommandPrimitive>
    )
  }
)

MultiSelect.displayName = "MultiSelect"

export { MultiSelect }