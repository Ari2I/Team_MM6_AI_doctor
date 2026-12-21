#!/bin/sh
set -eu

# Use the mode baked into the bundle. Never derive it from runtime Basic credentials.
case "$(cat /etc/nginx/auth-mode)" in
    accounts)
        status=$(curl --silent --max-time 10 --noproxy '*' --output /dev/null \
            --write-out '%{http_code}' http://api:8000/auth/me)
        if [ "$status" != 401 ]; then
            echo 'Accounts API unavailable or misconfigured.' >&2
            exit 1
        fi
        cat > /etc/nginx/basic-auth.conf <<'NGINX'
auth_basic off;
access_log off;
error_log /dev/stderr crit;
add_header Cache-Control "no-store" always;
add_header Content-Security-Policy "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'" always;
add_header X-Content-Type-Options nosniff always;
add_header X-Frame-Options DENY always;
add_header Referrer-Policy no-referrer always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
proxy_set_header Authorization "";
error_page 502 503 504 = @unavailable;
location @unavailable {
    default_type application/json;
    return 503 '{"errors":[{"level":"critical","code":"auth_unavailable","message":"Сервис временно недоступен.","row":null,"column":null}]}';
}
error_page 413 = @too_large;
location @too_large {
    default_type application/json;
    return 413 '{"errors":[{"level":"critical","code":"invalid_request","message":"Файл слишком большой.","row":null,"column":null}]}';
}
NGINX
        exit 0
        ;;
    basic) ;;
    *) exit 1 ;;
esac

if [ -z "${WEB_USER:-}" ] || [ -z "${WEB_PASSWORD:-}" ]; then
    printf '%s\n' 'auth_basic off;' > /etc/nginx/basic-auth.conf
    exit 0
fi
# htpasswd reads the password from stdin; do not log it or pass it as an argument.
umask 077
printf '%s\n' "$WEB_PASSWORD" | htpasswd -i -B -c /etc/nginx/.htpasswd "$WEB_USER" >/dev/null 2>&1
chown root:nginx /etc/nginx/.htpasswd
chmod 640 /etc/nginx/.htpasswd
printf '%s\n' 'auth_basic "Demo access";' 'auth_basic_user_file /etc/nginx/.htpasswd;' > /etc/nginx/basic-auth.conf
