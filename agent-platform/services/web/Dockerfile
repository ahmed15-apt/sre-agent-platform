# syntax=docker/dockerfile:1.7
# nginx-unprivileged runs as UID 101 and listens on 8080, so the container can
# run with readOnlyRootFilesystem and no capabilities.
FROM nginxinc/nginx-unprivileged:1.27-alpine

LABEL org.opencontainers.image.title="agent-platform-web" \
      org.opencontainers.image.source="https://github.com/ahmed15-apt/agent-platform" \
      org.opencontainers.image.licenses="MIT"

ENV API_HOST=api \
    API_PORT=80

COPY --chown=101:101 html/ /usr/share/nginx/html/
# Files in /etc/nginx/templates are rendered with envsubst on start, which is
# how API_HOST gets into the config without baking an address into the image.
COPY --chown=101:101 nginx/default.conf.template /etc/nginx/templates/default.conf.template

USER 101

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["wget", "-qO-", "http://127.0.0.1:8080/healthz"]

CMD ["nginx", "-g", "daemon off;"]
