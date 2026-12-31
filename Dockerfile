# Single stage: there is nothing to build. The image is the Chainguard nginx image plus
# one config file and two static files.
#
# Free Chainguard nginx (Nav's registry does not carry nginx – see Nav's Docker guidelines).
# Distroless (no shell), USER 65532, ENTRYPOINT=/usr/sbin/nginx
# CMD: -c /etc/nginx/nginx.conf -e /dev/stderr -g daemon off;
# Digest updated daily by .github/workflows/digestabot.yaml (PR, merged automatically
# when the checks pass – see auto-update.md).
FROM cgr.dev/chainguard/nginx:latest@sha256:7ff998da7f7fefcffe972025e06e69d1e4f351f37f51a512d2a0c22baeb8605a

# Replaces Chainguard's default nginx.conf completely. The only things served are the
# two files below and the health checks. Everything else is 404.
COPY nginx/nginx.conf /etc/nginx/nginx.conf

# Files are owned by root and read-only for the nginx user (65532).
COPY well-known/security.txt well-known/gpg-key.txt /srv/well-known/.well-known/

EXPOSE 8080
