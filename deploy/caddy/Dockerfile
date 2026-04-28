FROM caddy:2.11.1-builder AS builder

RUN xcaddy build \
    --with github.com/mholt/caddy-ratelimit \
    --with github.com/pberkel/caddy-storage-redis

FROM caddy:2.11.1

COPY --from=builder /usr/bin/caddy /usr/bin/caddy
