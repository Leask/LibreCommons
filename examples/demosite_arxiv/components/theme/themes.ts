export type ThemeId = "default" | (string & {});

export type ThemeMode = "light" | "dark";

export type ThemeModeSetting = ThemeMode | "system";

export type ThemeFontId = "montserrat" | "nunitoSans" | "poppins";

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
  background: "163 13% 10.5%",
  foreground: "191 73% 84.3%",
  card: "167 22% 8%",
  cardForeground: "191 73% 84.3%",
  popover: "167 22% 8%",
  popoverForeground: "191 73% 84.3%",
  primary: "190 100% 50%",
  primaryForeground: "0 0% 100%",
  secondary: "170 18% 18%",
  secondaryForeground: "191 73% 84.3%",
  muted: "170 18% 16%",
  mutedForeground: "190 12% 38%",
  accent: "191 73% 84.3%",
  accentForeground: "163 13% 10.5%",
  destructive: "0 62.8% 30.6%",
  destructiveForeground: "0 0% 98%",
  border: "170 18% 20%",
  input: "166 22% 8%",
  ring: "190 100% 50%",
  radius: "0.75rem",
  sidebarBackground: "163 13% 10.5%",
  sidebarForeground: "191 73% 84.3%",
  sidebarPrimary: "190 100% 50%",
  sidebarPrimaryForeground: "163 13% 10.5%",
  sidebarAccent: "170 18% 16%",
  sidebarAccentForeground: "191 73% 84.3%",
  sidebarBorder: "170 18% 20%",
  sidebarRing: "190 100% 50%",
  customBorderColor: "195 67% 84%",
  customDarkTextColor: "191 73% 84.3%",
};

const sageDarkTokens: ThemeTokens = {
  background: "208 68% 19.6%", // #103454
  foreground: "30.5 38.5% 72%", // #d3b89c
  card: "208.5 43.3% 27.6%", // #284865
  cardForeground: "30.5 38.5% 72%",
  popover: "208.5 43.3% 27.6%",
  popoverForeground: "30.5 38.5% 72%",
  primary: "175.2 60.2% 40.4%", // Stream Teal
  primaryForeground: "0 0% 100%",
  secondary: "154 39.6% 33.1%", // Saudi Green 80%
  secondaryForeground: "30.5 38.5% 72%",
  muted: "175.2 40.7% 52.4%", // Stream Teal 80%
  mutedForeground: "29.1 38.8% 83.3%", // Sand Gold 02 60%
  accent: "31.4 42.7% 59.6%", // Sand Gold 01
  accentForeground: "208 68% 19.6%",
  destructive: "0 84.2% 60.2%",
  destructiveForeground: "0 0% 98%",
  border: "207.8 29.7% 35.7%", // Sapphire Blue 80%
  input: "208.5 43.3% 27.6%",
  ring: "175.2 60.2% 40.4%",
  radius: "0.75rem",
  sidebarBackground: "210 66% 12%",
  sidebarForeground: "30.5 38.5% 72%",
  sidebarPrimary: "175.2 60.2% 40.4%",
  sidebarPrimaryForeground: "0 0% 100%",
  sidebarAccent: "154 39.6% 33.1%",
  sidebarAccentForeground: "30.5 38.5% 72%",
  sidebarBorder: "207.8 29.7% 28%",
  sidebarRing: "175.2 60.2% 40.4%",
  heroGradient:
    "linear-gradient(135deg, hsl(208 68% 19.6%) 0%, hsl(175.2 60.2% 40.4%) 100%)",
  sidebarGradient:
    "linear-gradient(180deg, hsl(208 68% 19.6%) 0%, hsl(154 39.6% 33.1%) 100%)",
  customBorderColor: "175.2 60.2% 58%",
  customDarkTextColor: "29.1 38.8% 83.3%",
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
  sage: {
    id: "sage",
    label: "SAGE",
    fonts: ["poppins"],
    defaultMode: "dark",
    modes: {
      light: sageDarkTokens, // TODO: replace with proper light tokens
      dark: sageDarkTokens,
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
