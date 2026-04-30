import type { Config } from "tailwindcss";
import tailwindcssAnimate from "tailwindcss-animate";
import tailwindcssTypography from "@tailwindcss/typography";

export default {
    darkMode: ["class"],
    content: [
    "./pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
  	extend: {
  		fontFamily: {
  			montserrat: [
  				'var(--font-montserrat)'
  			],
  			'nunito-sans': [
  				'var(--font-nunito-sans)'
  			],
  			poppins: [
  				'var(--font-poppins)'
  			],
  			geist: [
  				'var(--font-geist-sans)'
  			],
  			mono: [
  				'var(--font-geist-mono)'
  			],
  			'libre-caslon': [
  				'var(--font-libre-caslon)'
  			],
  			'source-serif': [
  				'var(--font-source-serif)'
  			]
  		},
  		colors: {
  			mist: '#f8fafc',
  			'sky-blue': '#00d4ff',
  			violet: '#00d4ff',
  			pewter: '#64748b',
  			slate: '#334155',
  			charcoal: '#0f0f0f',
  			'electric-blue': '#00d4ff',
  			'cyber-blue': '#00d4ff',
  			'bright-white': '#ffffff',
  			'pure-black': '#000000',
  			'dark-gray': '#0a0a0a',
  			background: 'hsl(var(--background))',
  			foreground: 'hsl(var(--foreground))',
  			card: {
  				DEFAULT: 'hsl(var(--card))',
  				foreground: 'hsl(var(--card-foreground))'
  			},
  			popover: {
  				DEFAULT: 'hsl(var(--popover))',
  				foreground: 'hsl(var(--popover-foreground))'
  			},
  			primary: {
  				DEFAULT: 'hsl(var(--primary))',
  				foreground: 'hsl(var(--primary-foreground))'
  			},
  			secondary: {
  				DEFAULT: 'hsl(var(--secondary))',
  				foreground: 'hsl(var(--secondary-foreground))'
  			},
  			muted: {
  				DEFAULT: 'hsl(var(--muted))',
  				foreground: 'hsl(var(--muted-foreground))'
  			},
  			accent: {
  				DEFAULT: 'hsl(var(--accent))',
  				foreground: 'hsl(var(--accent-foreground))'
  			},
  			destructive: {
  				DEFAULT: 'hsl(var(--destructive))',
  				foreground: 'hsl(var(--destructive-foreground))'
  			},
  			border: 'hsl(var(--border))',
  			input: 'hsl(var(--input))',
  			ring: 'hsl(var(--ring))',
  			chart: {
  				'1': 'hsl(var(--chart-1))',
  				'2': 'hsl(var(--chart-2))',
  				'3': 'hsl(var(--chart-3))',
  				'4': 'hsl(var(--chart-4))',
  				'5': 'hsl(var(--chart-5))'
  			},
  			sidebar: {
  				DEFAULT: 'hsl(var(--sidebar-background))',
  				foreground: 'hsl(var(--sidebar-foreground))',
  				primary: 'hsl(var(--sidebar-primary))',
  				'primary-foreground': 'hsl(var(--sidebar-primary-foreground))',
  				accent: 'hsl(var(--sidebar-accent))',
  				'accent-foreground': 'hsl(var(--sidebar-accent-foreground))',
  				border: 'hsl(var(--sidebar-border))',
  				ring: 'hsl(var(--sidebar-ring))'
  			},
  			brand: {
  				'surface-primary': 'hsl(var(--brand-surface-primary))',
  				'surface-secondary': 'hsl(var(--brand-surface-secondary))',
  				accent: 'hsl(var(--brand-accent-bg))',
  				'accent-hover': 'hsl(var(--brand-accent-hover))',
  				'muted-foreground': 'hsl(var(--brand-muted-foreground))',
  				'border-strong': 'hsl(var(--brand-border-strong))'
  			}
  		},
  		borderRadius: {
  			lg: 'var(--radius)',
  			md: 'calc(var(--radius) - 2px)',
  			sm: 'calc(var(--radius) - 4px)'
  		},
  		backgroundImage: {
  			'gradient-hero': 'var(--brand-hero-gradient)',
  			'gradient-sidebar': 'var(--brand-sidebar-gradient)',
  			'gradient-warm': 'var(--brand-warm-gradient)'
  		}
  	}
  },
  plugins: [tailwindcssAnimate, tailwindcssTypography],
} satisfies Config;
