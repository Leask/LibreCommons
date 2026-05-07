# ---- builder ----
FROM node:20-alpine AS builder
WORKDIR /app
ARG NEXT_PUBLIC_DEMOSITE_THEME
ENV NEXT_TELEMETRY_DISABLED=1
ENV NEXT_PUBLIC_DEMOSITE_THEME=${NEXT_PUBLIC_DEMOSITE_THEME}
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

# ---- runner ----
FROM node:20-alpine AS runner
WORKDIR /app
ARG NEXT_PUBLIC_DEMOSITE_THEME
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV NEXT_PUBLIC_DEMOSITE_THEME=${NEXT_PUBLIC_DEMOSITE_THEME}

COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
COPY --from=builder /app/public ./public

EXPOSE 3000
CMD ["node","server.js"]
