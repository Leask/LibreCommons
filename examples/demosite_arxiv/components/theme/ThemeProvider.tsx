"use client";

import * as React from "react";

import type {
  ThemeId,
  ThemeMode,
  ThemeModeSetting,
} from "@/components/theme/themes";

type ThemeProviderProps = {
  children: React.ReactNode;
  themeId: ThemeId;
  availableModes: ThemeMode[];
  defaultMode?: ThemeModeSetting;
};

type ThemeProviderState = {
  themeId: ThemeId;
  availableModes: ThemeMode[];
  mode: ThemeModeSetting;
  effectiveMode: ThemeMode;
  setMode: (mode: ThemeModeSetting) => void;
};

const ThemeProviderContext = React.createContext<ThemeProviderState | undefined>(
  undefined,
);

const mediaQuery = "(prefers-color-scheme: dark)";

const getPreferredMode = () => {
  if (typeof window === "undefined") {
    return "light";
  }
  return window.matchMedia(mediaQuery).matches ? "dark" : "light";
};

const resolveEffectiveMode = (
  requestedMode: ThemeModeSetting,
  availableModes: ThemeMode[],
  fallback: ThemeMode,
): ThemeMode => {
  if (requestedMode === "system") {
    const systemMode = getPreferredMode();
    return availableModes.includes(systemMode) ? systemMode : fallback;
  }

  return availableModes.includes(requestedMode) ? requestedMode : fallback;
};

export function ThemeProvider({
  children,
  themeId,
  availableModes,
  defaultMode,
}: ThemeProviderProps) {
  const safeModes = React.useMemo<ThemeMode[]>(() => {
    if (availableModes.length) {
      return availableModes;
    }

    if (defaultMode === "light" || defaultMode === "dark") {
      return [defaultMode];
    }

    return ["dark"];
  }, [availableModes, defaultMode]);

  const fallbackMode = React.useMemo<ThemeMode>(() => {
    return safeModes[0] ?? "dark";
  }, [safeModes]);

  const initialMode: ThemeModeSetting = defaultMode ?? fallbackMode;

  const [mode, setMode] = React.useState<ThemeModeSetting>(initialMode);
  const [effectiveMode, setEffectiveMode] = React.useState<ThemeMode>(() =>
    resolveEffectiveMode(initialMode, safeModes, fallbackMode),
  );

  React.useEffect(() => {
    const nextMode: ThemeModeSetting = defaultMode ?? fallbackMode;
    setMode((current) => (current === nextMode ? current : nextMode));
  }, [defaultMode, fallbackMode, themeId]);

  React.useEffect(() => {
    setEffectiveMode(resolveEffectiveMode(mode, safeModes, fallbackMode));
  }, [mode, safeModes, fallbackMode]);

  React.useEffect(() => {
    if (mode !== "system") {
      return;
    }

    const listener = (event: MediaQueryListEvent) => {
      const nextMode = event.matches ? "dark" : "light";
      setEffectiveMode(
        safeModes.includes(nextMode) ? nextMode : fallbackMode,
      );
    };

    const query = window.matchMedia(mediaQuery);
    query.addEventListener("change", listener);

    return () => {
      query.removeEventListener("change", listener);
    };
  }, [mode, safeModes, fallbackMode]);

  React.useEffect(() => {
    const root = window.document.documentElement;
    root.dataset.appTheme = themeId;
    root.dataset.colorMode = effectiveMode;
    root.style.colorScheme = effectiveMode;
    root.classList.remove("light", "dark");
    root.classList.add(effectiveMode);
  }, [themeId, effectiveMode]);

  const value = React.useMemo<ThemeProviderState>(
    () => ({
      themeId,
      availableModes: safeModes,
      mode,
      effectiveMode,
      setMode,
    }),
    [themeId, safeModes, mode, effectiveMode],
  );

  return (
    <ThemeProviderContext.Provider value={value}>
      {children}
    </ThemeProviderContext.Provider>
  );
}

export const useTheme = () => {
  const context = React.useContext(ThemeProviderContext);

  if (context === undefined) {
    throw new Error("useTheme must be used within a ThemeProvider");
  }

  return context;
};
