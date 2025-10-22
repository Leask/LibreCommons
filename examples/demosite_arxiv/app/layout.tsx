import type { Metadata } from "next";
import { Nunito_Sans } from 'next/font/google';
import localFont from "next/font/local";
import "./globals.css";
import { Suspense } from 'react';
import LoadingSpinner from '@/components/layout/LoadingSpinner';
import { ThemeProvider } from '@/components/theme/ThemeProvider';
import { AuthProvider } from '@/components/providers/AuthProvider';

const montserrat = localFont({
  src: [
    {
      path: './fonts/Montserrat-Light.woff2',
      weight: '300',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Light.woff',
      weight: '300',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Regular.woff2',
      weight: '400',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Regular.woff',
      weight: '400',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Medium.woff2',
      weight: '500',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Medium.woff',
      weight: '500',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-SemiBold.woff2',
      weight: '600',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-SemiBold.woff',
      weight: '600',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Bold.woff2',
      weight: '700',
      style: 'normal',
    },
    {
      path: './fonts/Montserrat-Bold.woff',
      weight: '700',
      style: 'normal',
    },
  ],
  variable: '--font-montserrat',
});

const nunito_sans = Nunito_Sans({
  subsets: ['latin'],
  display: 'swap',
  variable: '--font-nunito-sans',
});

export const metadata: Metadata = {
  title: {
    template: '%s | II-Commons',
    default: 'II-Commons',
  },
  description: 'II-Commons — AI-powered arXiv research search and analysis',
  keywords: ['II-Commons', 'arxiv', 'research', 'AI', 'paper analysis', 'search'],
  openGraph: {
    title: 'II-Commons',
    description: 'AI-powered arXiv research search and analysis',
    url: '/',
    siteName: 'II-Commons',
    locale: 'en_US',
    type: 'website',
    images: ['https://webstatics.ii.inc/II-Commons_OGImage.png'],
  },
  twitter: {
    card: 'summary_large_image',
    title: 'II-Commons',
    description: 'AI-powered arXiv research search and analysis',
    images: ['https://webstatics.ii.inc/II-Commons_OGImage.png'],
  },
  robots: {
    index: true,
    follow: true,
  },
  icons: {
    icon: '/favicon.ico',
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="dark" suppressHydrationWarning>
      <body
        className={`${montserrat.variable} ${nunito_sans.variable} bg-[#171E1C] text-cyan-100`}
        suppressHydrationWarning={true}
      >
        <ThemeProvider>
          <AuthProvider>
            <Suspense
              fallback={
                <div className="min-h-screen flex items-center justify-center bg-[#171E1C]">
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
