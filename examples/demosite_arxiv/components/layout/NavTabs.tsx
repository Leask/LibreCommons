"use client";
import { cn } from "@/lib/utils";

type TabKey = "most" | "top";

export function NavTabs({
  value,
  onChange,
  className,
}: {
  value: TabKey;
  onChange: (v: TabKey) => void;
  className?: string;
}) {
  const tabs: { key: TabKey; label: string }[] = [
    { key: "most", label: "Most Recent" },
    { key: "top", label: "Top Recent" },
  ];
  return (
    <div className={cn("inline-flex rounded-md border border-border/50 bg-card/70 backdrop-blur", className)}>
      {tabs.map((t, i) => (
        <button
          key={t.key}
          className={cn(
            "px-4 py-2 text-sm transition-colors",
            i === 0 && "rounded-l-md",
            i === tabs.length - 1 && "rounded-r-md",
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

