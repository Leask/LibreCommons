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
  brandSurfacePrimary: "0 0% 98%",
  brandSurfaceSecondary: "240 4.8% 95.9%",
  brandAccentBg: "195 100% 50%",
  brandAccentHover: "195 100% 40%",
  brandMutedForeground: "240 5.3% 26.1%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(195 100% 50%) 0%, hsl(217.2 91.2% 59.8%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(240 5.9% 10%) 0%, hsl(240 4.8% 95.9%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(240 4.8% 95.9%) 0%, hsl(240 5.9% 10%) 100%)",
  brandBorderStrong: "0 0% 89.8%",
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
  brandSurfacePrimary: "163 13% 10.5%",
  brandSurfaceSecondary: "170 18% 18%",
  brandAccentBg: "191 73% 84.3%",
  brandAccentHover: "190 100% 50%",
  brandMutedForeground: "191 73% 84.3%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(163 13% 10.5%) 0%, hsl(190 100% 50%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(163 13% 10.5%) 0%, hsl(170 18% 18%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(170 18% 18%) 0%, hsl(191 73% 84.3%) 100%)",
  brandBorderStrong: "170 18% 20%",
};

const sageDarkTokens: ThemeTokens = {
  // 品牌色映射：
  // Sapphire Blue #103454 → hsl(208.24 68% 19.61%)
  // Saudi Green #005430 → hsl(154.29 100% 16.47%)
  // Stream Teal #29a59b → hsl(175.16 60.19% 40.39%)
  // Slate Grey #333333 → hsl(0 0% 20%)
  // Sand Gold 01 #c49a6c → hsl(31.36 42.72% 59.61%)
  // Sand Gold 02 #d3b89c → hsl(30.55 38.46% 71.96%)
  background: "208.24 68% 19.61%", // Sapphire Blue
  foreground: "30.55 38.46% 71.96%", // Sand Gold 02
  card: "208.24 29.89% 35.69%", // Sapphire Blue 80%
  cardForeground: "30.55 38.46% 71.96%",
  popover: "208.24 29.89% 35.69%",
  popoverForeground: "30.55 38.46% 71.96%",
  primary: "154.29 39.72% 33.18%", // Saudi Green 80%
  primaryForeground: "0 0% 98%",
  secondary: "175.16 60.19% 40.39%", // Stream Teal
  secondaryForeground: "0 0% 98%",
  muted: "175.16 40.79% 52.31%", // Stream Teal 80%
  mutedForeground: "30.55 38.46% 77.57%", // Sand Gold 02（更亮）
  accent: "31.36 42.72% 59.61%", // Sand Gold 01
  accentForeground: "208.24 68% 19.61%",
  destructive: "0 84.2% 60.2%",
  destructiveForeground: "0 0% 98%",
  border: "208.24 29.89% 35.69%", // Sapphire Blue 80%
  input: "208.24 29.89% 35.69%",
  ring: "175.16 60.19% 40.39%",
  radius: "0.75rem",
  sidebarBackground: "208.24 68% 19.61%",
  sidebarForeground: "30.55 38.46% 71.96%",
  sidebarPrimary: "154.29 39.72% 33.18%",
  sidebarPrimaryForeground: "0 0% 98%",
  sidebarAccent: "175.16 60.19% 40.39%",
  sidebarAccentForeground: "0 0% 98%",
  sidebarBorder: "208.24 29.89% 35.69%",
  sidebarRing: "175.16 60.19% 40.39%",
  brandSurfacePrimary: "208.24 68% 19.61%",
  brandSurfaceSecondary: "154.29 39.72% 33.18%",
  brandAccentBg: "31.36 42.72% 59.61%",
  brandAccentHover: "30.55 38.46% 71.96%",
  brandMutedForeground: "30.55 38.46% 77.57%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(208.24 68% 19.61%) 0%, hsl(175.16 60.19% 40.39%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(208.24 68% 19.61%) 0%, hsl(154.29 39.72% 33.18%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(31.36 42.72% 59.61%) 0%, hsl(30.55 38.46% 71.96%) 100%)",
  brandBorderStrong: "208.24 29.89% 35.69%",
  customBorderColor: "175.16 60.19% 40.39%",
  customDarkTextColor: "30.55 38.46% 71.96%",
};

const sageLightTokens: ThemeTokens = {
  ...defaultLightTokens,
  primary: "154.29 39.72% 33.18%",
  primaryForeground: "0 0% 98%",
  secondary: "175.16 60.19% 40.39%",
  secondaryForeground: "0 0% 98%",
  accent: "31.36 42.72% 59.61%",
  accentForeground: "240 10% 3.9%",
  brandSurfacePrimary: "0 0% 100%",
  brandSurfaceSecondary: "208.24 68% 19.61%",
  brandAccentBg: "31.36 42.72% 59.61%",
  brandAccentHover: "30.55 38.46% 71.96%",
  brandMutedForeground: "240 10% 26%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(208.24 68% 19.61%) 0%, hsl(175.16 60.19% 40.39%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(208.24 68% 19.61%) 0%, hsl(154.29 39.72% 33.18%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(31.36 42.72% 59.61%) 0%, hsl(30.55 38.46% 71.96%) 100%)",
  brandBorderStrong: "0 0% 89.8%",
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
      light: sageLightTokens,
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
