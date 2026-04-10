export type ThemeId = "default" | "ii-2025" | (string & {});

export type ThemeMode = "light" | "dark";

export type ThemeModeSetting = ThemeMode | "system";

export type ThemeFontId = "montserrat" | "nunitoSans" | "poppins" | "geist" | "libreCaslon" | "sourceSerif";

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

const ii2025LightTokens: ThemeTokens = {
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

const ii2025DarkTokens: ThemeTokens = {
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


const defaultLightTokens: ThemeTokens = {
  background: "45 38.1% 91.8%",
  foreground: "215 61.5% 15.3%",
  card: "0 0% 100%",
  cardForeground: "215 61.5% 15.3%",
  popover: "45 38.1% 91.8%",
  popoverForeground: "215 61.5% 15.3%",
  primary: "215 61.5% 15.3%",
  primaryForeground: "45 38.1% 91.8%",
  secondary: "189 56.6% 83.7%",
  secondaryForeground: "215 61.5% 15.3%",
  muted: "200 8.8% 92.7%",
  mutedForeground: "214 14.3% 38.4%",
  accent: "189 56.6% 83.7%",
  accentForeground: "215 61.5% 15.3%",
  destructive: "0 84.2% 60.2%",
  destructiveForeground: "0 0% 98%",
  border: "214 14.3% 38.4%",
  input: "200 8.8% 92.7%",
  ring: "215 41.5% 65.7%",
  radius: "0.75rem",
  sidebarBackground: "45 38.1% 91.8%",
  sidebarForeground: "215 61.5% 15.3%",
  sidebarPrimary: "215 61.5% 15.3%",
  sidebarPrimaryForeground: "45 38.1% 91.8%",
  sidebarAccent: "189 56.6% 83.7%",
  sidebarAccentForeground: "215 61.5% 15.3%",
  sidebarBorder: "214 14.3% 38.4%",
  sidebarRing: "215 41.5% 65.7%",
  brandSurfacePrimary: "45 38.1% 91.8%",
  brandSurfaceSecondary: "200 8.8% 92.7%",
  brandAccentBg: "215 61.5% 15.3%",
  brandAccentHover: "215 41.5% 65.7%",
  brandMutedForeground: "214 14.3% 38.4%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(45 38.1% 91.8%) 0%, hsl(189 56.6% 83.7%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(45 38.1% 91.8%) 0%, hsl(200 8.8% 92.7%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(45 38.1% 91.8%) 0%, hsl(97.5 21.1% 91.4%) 100%)",
  brandBorderStrong: "214 14.3% 38.4%",
};

const defaultDarkTokens: ThemeTokens = {
  background: "215 61.5% 15.3%",
  foreground: "45 38.1% 91.8%",
  card: "214 14.3% 38.4%",
  cardForeground: "45 38.1% 91.8%",
  popover: "215 61.5% 15.3%",
  popoverForeground: "45 38.1% 91.8%",
  primary: "189 56.6% 83.7%",
  primaryForeground: "215 61.5% 15.3%",
  secondary: "215 41.5% 65.7%",
  secondaryForeground: "45 38.1% 91.8%",
  muted: "214 14.3% 38.4%",
  mutedForeground: "200 8.8% 92.7%",
  accent: "189 56.6% 83.7%",
  accentForeground: "215 61.5% 15.3%",
  destructive: "0 62.8% 30.6%",
  destructiveForeground: "0 0% 98%",
  border: "215 41.5% 65.7%",
  input: "214 14.3% 38.4%",
  ring: "189 56.6% 83.7%",
  radius: "0.75rem",
  sidebarBackground: "215 61.5% 15.3%",
  sidebarForeground: "45 38.1% 91.8%",
  sidebarPrimary: "189 56.6% 83.7%",
  sidebarPrimaryForeground: "215 61.5% 15.3%",
  sidebarAccent: "215 41.5% 65.7%",
  sidebarAccentForeground: "45 38.1% 91.8%",
  sidebarBorder: "214 14.3% 38.4%",
  sidebarRing: "189 56.6% 83.7%",
  customBorderColor: "215 41.5% 65.7%",
  customDarkTextColor: "45 38.1% 91.8%",
  brandSurfacePrimary: "215 61.5% 15.3%",
  brandSurfaceSecondary: "214 14.3% 38.4%",
  brandAccentBg: "189 56.6% 83.7%",
  brandAccentHover: "189 56.6% 70%",
  brandMutedForeground: "200 8.8% 92.7%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(215 61.5% 15.3%) 0%, hsl(215 41.5% 65.7%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(215 61.5% 15.3%) 0%, hsl(214 14.3% 38.4%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(214 14.3% 38.4%) 0%, hsl(215 41.5% 65.7%) 100%)",
  brandBorderStrong: "215 41.5% 65.7%",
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
  foreground: "31.36 42.72% 59.61%", // Sand Gold 01
  card: "208.24 29.89% 35.69%", // Sapphire Blue 80%
  cardForeground: "31.36 42.72% 59.61%",
  popover: "208.24 29.89% 35.69%",
  popoverForeground: "31.36 42.72% 59.61%",
  primary: "154.29 39.72% 33.18%", // Saudi Green 80%
  primaryForeground: "0 0% 98%",
  secondary: "175.16 60.19% 40.39%", // Stream Teal
  secondaryForeground: "0 0% 98%",
  muted: "175.16 40.79% 52.31%", // Stream Teal 80%
  mutedForeground: "30.55 38.46% 71.96%", // Sand Gold 02
  accent: "31.36 42.72% 59.61%", // Sand Gold 01
  accentForeground: "208.24 68% 19.61%",
  destructive: "0 84.2% 60.2%",
  destructiveForeground: "0 0% 98%",
  border: "208.24 29.89% 35.69%", // Sapphire Blue 80%
  input: "208.24 29.89% 35.69%",
  ring: "175.16 60.19% 40.39%",
  radius: "0.75rem",
  sidebarBackground: "208.24 68% 19.61%",
  sidebarForeground: "31.36 42.72% 59.61%",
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
  brandMutedForeground: "31.36 42.72% 59.61%",
  brandHeroGradient:
    "linear-gradient(135deg, hsl(208.24 68% 19.61%) 0%, hsl(175.16 60.19% 40.39%) 100%)",
  brandSidebarGradient:
    "linear-gradient(180deg, hsl(208.24 68% 19.61%) 0%, hsl(154.29 39.72% 33.18%) 100%)",
  brandWarmGradient:
    "linear-gradient(135deg, hsl(31.36 42.72% 59.61%) 0%, hsl(30.55 38.46% 71.96%) 100%)",
  brandBorderStrong: "208.24 29.89% 35.69%",
  customBorderColor: "175.16 60.19% 40.39%",
  customDarkTextColor: "31.36 42.72% 59.61%",
};

const sageLightTokens: ThemeTokens = {
  ...ii2025LightTokens,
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
    label: "Intelligent Internet",
    fonts: ["libreCaslon", "sourceSerif"],
    defaultMode: "light",
    modes: {
      light: defaultLightTokens,
      dark: defaultDarkTokens,
    },
  },
  "ii-2025": {
    id: "ii-2025",
    label: "II 2025",
    fonts: ["montserrat", "nunitoSans"],
    defaultMode: "dark",
    modes: {
      light: ii2025LightTokens,
      dark: ii2025DarkTokens,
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
