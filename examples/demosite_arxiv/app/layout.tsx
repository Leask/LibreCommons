import type { Metadata } from "next";
import { Nunito_Sans } from "next/font/google";
import localFont from "next/font/local";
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

const montserrat = localFont({
  src: [
    {
      path: "./fonts/Montserrat-Light.woff2",
      weight: "300",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Light.woff",
      weight: "300",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Regular.woff2",
      weight: "400",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Regular.woff",
      weight: "400",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Medium.woff2",
      weight: "500",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Medium.woff",
      weight: "500",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-SemiBold.woff2",
      weight: "600",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-SemiBold.woff",
      weight: "600",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Bold.woff2",
      weight: "700",
      style: "normal",
    },
    {
      path: "./fonts/Montserrat-Bold.woff",
      weight: "700",
      style: "normal",
    },
  ],
  variable: "--font-montserrat",
});

const nunitoSans = Nunito_Sans({
  subsets: ["latin"],
  display: "swap",
  variable: "--font-nunito-sans",
});

const fontClassMap: Record<ThemeFontId, string> = {
  montserrat: montserrat.variable,
  nunitoSans: nunitoSans.variable,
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

  const bodyClassName = clsx(
    fontVariables,
    activeTheme.fonts.includes("montserrat") && "font-montserrat",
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
