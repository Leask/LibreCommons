import type { Metadata } from "next";
import { Montserrat, Nunito_Sans, Poppins } from "next/font/google";
import { GeistSans } from "geist/font/sans";
import { GeistMono } from "geist/font/mono";
import "./globals.css";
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

const fontClassMap: Record<ThemeFontId, string> = {
  montserrat: montserrat.variable,
  nunitoSans: nunitoSans.variable,
  poppins: poppins.variable,
};

const fontUtilityClassMap: Partial<Record<ThemeFontId, string>> = {
  montserrat: "font-montserrat",
  nunitoSans: "font-nunito-sans",
  poppins: "font-poppins",
};

export const metadata: Metadata = {
  title: {
    template: "%s | II-Commons",
    default: "II-Commons",
  },
  description: "",
  keywords: ["II-Commons", "arxiv", "research", "AI", "paper analysis", "search"],
  openGraph: {
    title: "II-Commons",
    description: "",
    url: "/",
    siteName: "II-Commons",
    locale: "en_US",
    type: "website",
    images: ["https://webstatics.ii.inc/OGImage-final.png"],
  },
  twitter: {
    card: "summary_large_image",
    title: "II-Commons",
    description: "",
    images: ["https://webstatics.ii.inc/OGImage-final.png"],
  },
  robots: {
    index: true,
    follow: true,
  },
  icons: {
    icon: "/favicon.ico",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const { theme: activeTheme, colorMode: initialColorMode } =
    resolveThemeAndMode(process.env.NEXT_PUBLIC_DEMOSITE_THEME);

  const fontVariables = activeTheme.fonts
    .map((fontId) => fontClassMap[fontId])
    .filter(Boolean);

  const baseFontClass = fontUtilityClassMap[activeTheme.fonts[0]];
  const additionalFontClasses = activeTheme.fonts
    .slice(1)
    .map((fontId) => fontUtilityClassMap[fontId])
    .filter(Boolean);

  const bodyClassName = clsx(
    GeistSans.variable,
    GeistMono.variable,
    fontVariables,
    baseFontClass,
    additionalFontClasses,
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
