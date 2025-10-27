export type ThemeId = "default" | (string & {});

export type ThemeMode = "light" | "dark";

export type ThemeModeSetting = ThemeMode | "system";

export type ThemeFontId = "montserrat" | "nunitoSans";

export type ThemeTokens = {
  background: string;
  foreground: string;
  card: string;
  cardForeground: string;
  popover: string;
  popoverForeground: string;
  primary: string;
  primaryForeground: string;
  secondary: string;
  secondaryForeground: string;
  muted: string;
  mutedForeground: string;
  accent: string;
  accentForeground: string;
  destructive: string;
  destructiveForeground: string;
  border: string;
  input: string;
  ring: string;
  radius: string;
  sidebarBackground: string;
  sidebarForeground: string;
  sidebarPrimary: string;
  sidebarPrimaryForeground: string;
  sidebarAccent: string;
  sidebarAccentForeground: string;
  sidebarBorder: string;
  sidebarRing: string;
} & Partial<Record<string, string>>;

export type ThemeDefinition = {
  id: ThemeId;
  label: string;
  fonts: ThemeFontId[];
  defaultMode: ThemeMode;
  modes: Record<ThemeMode, ThemeTokens>;
};

const defaultLightTokens: ThemeTokens = {
  background: "0 0% 100%",
  foreground: "0 0% 3.9%",
  card: "0 0% 100%",
  cardForeground: "0 0% 3.9%",
  popover: "0 0% 100%",
  popoverForeground: "0 0% 3.9%",
  primary: "195 100% 50%",
  primaryForeground: "0 0% 98%",
  secondary: "0 0% 96.1%",
  secondaryForeground: "0 0% 9%",
  muted: "0 0% 96.1%",
  mutedForeground: "0 0% 45.1%",
  accent: "195 100% 50%",
  accentForeground: "0 0% 9%",
  destructive: "0 84.2% 60.2%",
  destructiveForeground: "0 0% 98%",
  border: "0 0% 89.8%",
  input: "0 0% 89.8%",
  ring: "195 100% 50%",
  radius: "0.75rem",
  sidebarBackground: "0 0% 98%",
  sidebarForeground: "240 5.3% 26.1%",
  sidebarPrimary: "240 5.9% 10%",
  sidebarPrimaryForeground: "0 0% 98%",
  sidebarAccent: "240 4.8% 95.9%",
  sidebarAccentForeground: "240 5.9% 10%",
  sidebarBorder: "220 13% 91%",
  sidebarRing: "217.2 91.2% 59.8%",
};

const defaultDarkTokens: ThemeTokens = {
  background: "0 0% 2%",
  foreground: "0 0% 98%",
  card: "0 0% 4%",
  cardForeground: "0 0% 98%",
  popover: "0 0% 4%",
  popoverForeground: "0 0% 98%",
  primary: "195 100% 50%",
  primaryForeground: "0 0% 98%",
  secondary: "0 0% 6%",
  secondaryForeground: "0 0% 98%",
  muted: "0 0% 6%",
  mutedForeground: "0 0% 70%",
  accent: "195 100% 50%",
  accentForeground: "0 0% 98%",
  destructive: "0 62.8% 30.6%",
  destructiveForeground: "0 0% 98%",
  border: "0 0% 30%",
  input: "0 0% 6%",
  ring: "195 100% 50%",
  radius: "0.75rem",
  sidebarBackground: "163 14% 10%",
  sidebarForeground: "240 4.8% 95.9%",
  sidebarPrimary: "224.3 76.3% 48%",
  sidebarPrimaryForeground: "0 0% 100%",
  sidebarAccent: "240 3.7% 15.9%",
  sidebarAccentForeground: "240 4.8% 95.9%",
  sidebarBorder: "220 13% 91%",
  sidebarRing: "217.2 91.2% 59.8%",
  customBorderColor: "195 67% 84%",
  customDarkTextColor: "194 30% 38%",
};

export const themeRegistry: Record<ThemeId, ThemeDefinition> = {
  default: {
    id: "default",
    label: "Default",
    fonts: ["montserrat", "nunitoSans"],
    defaultMode: "dark",
    modes: {
      light: defaultLightTokens,
      dark: defaultDarkTokens,
    },
  },
};

export const DEFAULT_THEME_ID: ThemeId = "default";

export function listThemes(): ThemeDefinition[] {
  return Object.values(themeRegistry);
}

export function resolveTheme(themeId?: string | null): ThemeDefinition {
  if (!themeId) {
    return themeRegistry[DEFAULT_THEME_ID];
  }

  const normalisedId = themeId.toLowerCase() as ThemeId;
  return themeRegistry[normalisedId] ?? themeRegistry[DEFAULT_THEME_ID];
}

export function resolveColorMode(
  theme: ThemeDefinition,
  requestedMode?: ThemeModeSetting,
): ThemeMode {
  const availableModes = Object.keys(theme.modes) as ThemeMode[];
  const fallbackMode = theme.defaultMode;

  if (!requestedMode || requestedMode === "system") {
    return fallbackMode;
  }

  return availableModes.includes(requestedMode) ? requestedMode : fallbackMode;
}

export type ResolvedTheme = {
  theme: ThemeDefinition;
  colorMode: ThemeMode;
};

export function resolveThemeAndMode(
  themeId?: string | null,
  requestedMode?: ThemeModeSetting,
): ResolvedTheme {
  const theme = resolveTheme(themeId);
  const colorMode = resolveColorMode(theme, requestedMode);

  return { theme, colorMode };
}
