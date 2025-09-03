"use client";
import { cn } from "@/lib/utils";

export type WindowKey = "day" | "3d" | "week" | "month";

export function TimeWindowToggle({
  value,
  onChange,
  className,
}: {
  value: WindowKey;
  onChange: (v: WindowKey) => void;
  className?: string;
}) {
  const wins: { key: WindowKey; label: string }[] = [
    { key: "day", label: "Last day" },
    { key: "3d", label: "Last 3 days" },
    { key: "week", label: "Last week" },
    { key: "month", label: "Last month" },
  ];
  return (
    <div className={cn("inline-flex rounded-md border border-border/50 bg-card/70 backdrop-blur", className)}>
      {wins.map((t, i) => (
        <button
          key={t.key}
          className={cn(
            "px-3 py-1.5 text-xs transition-colors",
            i === 0 && "rounded-l-md",
            i === wins.length - 1 && "rounded-r-md",
            value === t.key ? "bg-primary/10 text-primary" : "text-muted-foreground hover:text-foreground"
          )}
          onClick={() => onChange(t.key)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

