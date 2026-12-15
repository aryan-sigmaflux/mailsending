# Private recursive DNS resolver for blacklist (DNSBL) lookups.
# Public resolvers like 8.8.8.8 and 1.1.1.1 are refused or silently answered "not listed" by URIBL, SURBL and
# Spamhaus, so the API asks this resolver instead. It is reachable only on the internal sfmail network.
FROM alpine:3.20
RUN apk add --no-cache unbound drill
COPY unbound.conf /etc/unbound/unbound.conf
EXPOSE 53/udp 53/tcp
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD drill -Q @127.0.0.1 example.com >/dev/null || exit 1
CMD ["unbound", "-d", "-c", "/etc/unbound/unbound.conf"]
