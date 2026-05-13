import type { Metadata } from "next";
import { Montserrat, Nunito_Sans, Poppins, Libre_Caslon_Text, Source_Serif_4 } from "next/font/google";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import "./globals.css";
import "katex/dist/katex.min.css";
import { Suspense } from "react";
import clsx from "clsx";
import LoadingSpinner from "@/components/layout/LoadingSpinner";
import { ThemeProvider } from "@/components/theme/ThemeProvider";
import { AuthProvider } from "@/components/providers/AuthProvider";
import {
  resolveThemeAndMode,
  type ThemeFontId,
  type ThemeMode,
} from "@/components/theme/themes";

const montserrat = Montserrat({
  subsets: ["latin"],
  display: "swap",
  weight: ["300", "400", "500", "600", "700"],
  variable: "--font-montserrat",
});

const nunitoSans = Nunito_Sans({
  subsets: ["latin"],
  display: "swap",
  variable: "--font-nunito-sans",
});

const poppins = Poppins({
  subsets: ["latin"],
  display: "swap",
  weight: ["300", "400", "500", "600", "700"],
  variable: "--font-poppins",
});

const libreCaslon = Libre_Caslon_Text({
  subsets: ["latin"],
  display: "swap",
  weight: ["400", "700"],
  variable: "--font-libre-caslon",
});

const sourceSerif = Source_Serif_4({
  subsets: ["latin"],
  display: "swap",
  weight: ["300", "400", "600", "700"],
  variable: "--font-source-serif",
});

const fontClassMap: Record<ThemeFontId, string> = {
  montserrat: montserrat.variable,
  nunitoSans: nunitoSans.variable,
  poppins: poppins.variable,
  geist: GeistSans.variable,
  libreCaslon: libreCaslon.variable,
  sourceSerif: sourceSerif.variable,
};

const fontUtilityClassMap: Partial<Record<ThemeFontId, string>> = {
  montserrat: "font-montserrat",
  nunitoSans: "font-nunito-sans",
  poppins: "font-poppins",
  geist: "font-geist",
  libreCaslon: "font-libre-caslon",
  sourceSerif: "font-source-serif",
};

const resolvedThemeConfig = resolveThemeAndMode(
  process.env.NEXT_PUBLIC_DEMOSITE_THEME,
);

const faviconBasePath = `/favicon/${resolvedThemeConfig.theme.id}`;
const themeBrandName =
  resolvedThemeConfig.theme.id === "sage" ? "SAGE" : "II-Commons";

export const metadata: Metadata = {
  metadataBase: process.env.NEXT_PUBLIC_BASE_URL ? new URL(process.env.NEXT_PUBLIC_BASE_URL) : undefined,
  title: {
    template: `%s | ${themeBrandName}`,
    default: themeBrandName,
  },
  description: "",
  keywords: ["II-Commons", "arxiv", "research", "AI", "paper analysis", "search"],
  openGraph: {
    title: themeBrandName,
    description: "",
    url: "/",
    siteName: themeBrandName,
    locale: "en_US",
    type: "website",
    images: ["https://webstatics.ii.inc/OGImages/OG-Image-Commons.png"],
  },
  twitter: {
    card: "summary_large_image",
    title: themeBrandName,
    description: "",
    images: ["https://webstatics.ii.inc/OGImages/OGImage-Commons.png"],
  },
  robots: {
    index: true,
    follow: true,
  },
  icons: {
    icon: [
      {
        url: `${faviconBasePath}/favicon-32x32.png`,
        sizes: "32x32",
        type: "image/png",
      },
      {
        url: `${faviconBasePath}/favicon-16x16.png`,
        sizes: "16x16",
        type: "image/png",
      },
    ],
    apple: [
      {
        url: `${faviconBasePath}/apple-touch-icon.png`,
        sizes: "180x180",
      },
    ],
  },
};

export const viewport = {
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const { theme: activeTheme, colorMode: initialColorMode } =
    resolvedThemeConfig;

  const fontVariables = activeTheme.fonts
    .map((fontId) => fontClassMap[fontId])
    .filter(Boolean);

  const baseFontClass =
    fontUtilityClassMap[activeTheme.fonts[0]] ?? "font-sans";

  const bodyClassName = clsx(
    GeistSans.variable,
    GeistMono.variable,
    fontVariables,
    baseFontClass,
    "antialiased",
  );

  const availableModes = Object.keys(activeTheme.modes) as ThemeMode[];

  return (
    <html
      lang="en"
      className={initialColorMode === "dark" ? "dark" : undefined}
      data-app-theme={activeTheme.id}
      data-color-mode={initialColorMode}
      style={{ colorScheme: initialColorMode }}
      suppressHydrationWarning
    >
      <body className={bodyClassName} suppressHydrationWarning>
        <ThemeProvider
          themeId={activeTheme.id}
          availableModes={availableModes}
          defaultMode={initialColorMode}
        >
          <AuthProvider>
            <Suspense
              fallback={
                <div className="min-h-screen flex items-center justify-center bg-background">
                  <LoadingSpinner />
                </div>
              }
            >
              {children}
            </Suspense>
          </AuthProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
