FROM nginx:1.25.3-alpine

RUN rm /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/conf.d/
COPY errors /usr/share/nginx/html/errors
COPY 40-legacy-allowlist.sh /docker-entrypoint.d/40-legacy-allowlist.sh
RUN sed -i 's/\r$//' /docker-entrypoint.d/40-legacy-allowlist.sh \
    && chmod +x /docker-entrypoint.d/40-legacy-allowlist.sh \
    && /docker-entrypoint.d/40-legacy-allowlist.sh
