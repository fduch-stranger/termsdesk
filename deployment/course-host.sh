#!/usr/bin/env bash
# Run as root on the dedicated course EC2 instance. Variables come from EC2 user data.
set -euo pipefail
umask 077
export DEBIAN_FRONTEND=noninteractive
. /etc/course-release
root="/opt/course/releases/$RELEASE"
cd "$root"
apt-get update -qq
apt-get install -y --no-install-recommends docker.io postgresql nginx openssl python3-venv ca-certificates curl cron
systemctl enable --now docker postgresql nginx
install -d -m 0755 /var/www/acme
token=$(curl -fsS -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 3600' http://169.254.169.254/latest/api/token)
address=$(curl -fsS -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
cat >/etc/nginx/sites-available/default <<EOF
server {
    listen 80 default_server;
    server_name _;
    location /.well-known/acme-challenge/ { root /var/www/acme; }
    location / { return 301 https://$address\$request_uri; }
}
EOF
systemctl reload nginx
python3 -m venv /opt/course-certbot
/opt/course-certbot/bin/pip install -q 'certbot>=5.4,<7'
install -d -m 0700 /etc/course-web-tls
cat >/usr/local/sbin/course-request-certificate <<EOF
#!/bin/bash
set -euo pipefail
/opt/course-certbot/bin/certbot certonly --non-interactive --agree-tos --register-unsafely-without-email \
  --preferred-profile shortlived --webroot -w /var/www/acme --ip-address "$address" --keep-until-expiring
install -m 600 /etc/letsencrypt/live/$address/privkey.pem /etc/course-web-tls/privkey.pem.next
install -m 644 /etc/letsencrypt/live/$address/fullchain.pem /etc/course-web-tls/fullchain.pem.next
mv /etc/course-web-tls/privkey.pem.next /etc/course-web-tls/privkey.pem
mv /etc/course-web-tls/fullchain.pem.next /etc/course-web-tls/fullchain.pem
nginx -t && systemctl reload nginx
EOF
chmod 700 /usr/local/sbin/course-request-certificate
if [[ ! -s /etc/course-web-tls/fullchain.pem ]]; then
    # Keep private infrastructure setup independent from the CA. Readiness is checked with a trusted client externally.
    openssl req -x509 -newkey rsa:2048 -noenc -days 2 -subj "/CN=$address" -addext "subjectAltName=IP:$address" \
        -keyout /etc/course-web-tls/privkey.pem -out /etc/course-web-tls/fullchain.pem
fi
if ! /usr/local/sbin/course-request-certificate; then
    echo "Certificate issuance pending. The scheduled job will retry."
fi
cat >/etc/cron.d/course-certificate <<'EOF'
17 */6 * * * root /usr/local/sbin/course-request-certificate
EOF
chmod 644 /etc/cron.d/course-certificate
cat >>/etc/nginx/sites-available/default <<EOF
server {
    listen 443 ssl default_server;
    server_name $address;
    ssl_certificate /etc/course-web-tls/fullchain.pem;
    ssl_certificate_key /etc/course-web-tls/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 21m;
    add_header Strict-Transport-Security 'max-age=86400' always;
    access_log off;
    location ~ ^/static/(.+\.mjs)\$ { alias /var/www/course-static/\$1; types { text/javascript mjs; } }
    location /static/ { alias /var/www/course-static/; }
    location / {
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_read_timeout 100s;
        proxy_pass http://127.0.0.1:8000;
    }
}
EOF
nginx -t && systemctl reload nginx

# Only loopback PostgreSQL is reachable. The web and worker verify its exact TLS hostname.
dbdir=/etc/course-db-tls
install -d -m 0755 "$dbdir"
if [[ ! -s $dbdir/server.key ]]; then
    openssl req -x509 -newkey rsa:3072 -noenc -days 365 -keyout "$dbdir/server.key" -out "$dbdir/server.crt" \
        -subj '/CN=localhost' -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' -addext 'basicConstraints=critical,CA:TRUE'
    chown postgres:postgres "$dbdir/server.key"
    chmod 600 "$dbdir/server.key"
    chmod 644 "$dbdir/server.crt"
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET ssl_cert_file = '$dbdir/server.crt'"
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c "ALTER SYSTEM SET ssl_key_file = '$dbdir/server.key'"
    systemctl restart postgresql
fi
if [[ ! -s /etc/course-app.env ]]; then
    dbpass=$(openssl rand -hex 32)
    cat >/etc/course-app.env <<EOF
DJANGO_SECRET_KEY=$(openssl rand -hex 48)
DJANGO_ALLOWED_HOSTS=$address,localhost
TRUST_HTTPS_PROXY=true
DJANGO_SSL_REDIRECT=true
DB_USER=course_app
DB_PASSWORD=$dbpass
DB_HOST=127.0.0.1
DB_PORT=5432
DB_SSLMODE=verify-full
DB_SSLROOTCERT=/run/db.crt
DEMO_AI_EXTRACTION=bedrock
AWS_REGION=$AWS_DEFAULT_REGION
AWS_DEFAULT_REGION=$AWS_DEFAULT_REGION
EVIDENCE_ROOT=/data/evidence
EOF
fi
dbpass=$(sed -n 's/^DB_PASSWORD=//p' /etc/course-app.env)
if ! runuser -u postgres -- psql -Atc "select 1 from pg_roles where rolname='course_app'" | grep -qx 1; then
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 <<EOF
CREATE ROLE course_app LOGIN PASSWORD '$dbpass';
EOF
fi
unset dbpass
# Each committed assignment release starts with its own classroom data.
course_db="supplier_terms_${RELEASE}"
evidence_dir="/var/lib/course/$RELEASE/evidence"
if ! runuser -u postgres -- psql -Atc "SELECT 1 FROM pg_database WHERE datname='$course_db'" | grep -qx 1; then
    runuser -u postgres -- createdb --owner=course_app "$course_db"
fi
install -d -m 0700 -o 10001 -g 10001 "$evidence_dir"
docker build --target app -t "course-app:$RELEASE" .
aws ecr get-login-password --region "$AWS_DEFAULT_REGION" | docker login --username AWS --password-stdin "${REGISTRY%%/*}"
docker tag "course-app:$RELEASE" "$REGISTRY:$RELEASE"
docker push "$REGISTRY:$RELEASE"
docker logout "${REGISTRY%%/*}"
unit=$(docker create "course-app:$RELEASE")
mkdir -p /var/www/course-static
docker cp "$unit":/app/private/static/. /var/www/course-static/
docker rm "$unit"
chmod -R a+rX /var/www/course-static
aws s3 cp "s3://$BUCKET/bootstrap/accounts.json" /run/course-accounts.json --only-show-errors
chown 10001:10001 /run/course-accounts.json
common=(--network host --read-only --tmpfs /tmp:rw,nosuid,nodev,size=256m --cap-drop ALL --security-opt no-new-privileges
        --env-file /etc/course-app.env -e "FINANCE_WORKSPACE=Jensen Retail A/S" -e "DB_NAME=$course_db" -v "$evidence_dir:/data/evidence" -v "$dbdir/server.crt:/run/db.crt:ro")
docker run --rm "${common[@]}" "course-app:$RELEASE" python manage.py migrate --noinput
chmod -R a+rX "$root/samples"
chmod a+r "$root/deployment/seed_course.py" "$root/supplier-terms-test-pack.json"
docker run --rm "${common[@]}" -v /run/course-accounts.json:/run/course-accounts.json:ro \
    -v "$root/samples:/app/samples:ro" \
    -v "$root/supplier-terms-test-pack.json:/app/supplier-terms-test-pack.json:ro" \
    -v "$root/deployment/seed_course.py:/app/deployment/seed_course.py:ro" \
    "course-app:$RELEASE" python /app/deployment/seed_course.py
rm -f /run/course-accounts.json
for service in web worker; do
    if docker container inspect "course-$service" >/dev/null 2>&1; then docker rm -f "course-$service"; fi
    if [[ $service == web ]]; then
        command=(gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 2 --timeout 90 --error-logfile -)
    else
        command=(python manage.py run_worker)
    fi
    docker run -d --restart unless-stopped --name "course-$service" "${common[@]}" \
        --log-driver awslogs --log-opt "awslogs-group=$LOG_GROUP" --log-opt "awslogs-region=$AWS_DEFAULT_REGION" \
        --log-opt "awslogs-stream=$service" "course-app:$RELEASE" "${command[@]}"
done
cat >/usr/local/sbin/course-backup <<'EOF'
#!/bin/bash
set -euo pipefail
umask 077
. /etc/course-release
dump=$(mktemp)
trap 'rm -f "$dump"' EXIT
runuser -u postgres -- pg_dump -Fc "supplier_terms_${RELEASE}" >"$dump"
aws s3 sync "/var/lib/course/$RELEASE/evidence" "s3://$BUCKET/evidence/" --only-show-errors
aws s3 cp "$dump" "s3://$BUCKET/backups/supplier_terms.dump" --only-show-errors
EOF
chmod 700 /usr/local/sbin/course-backup
echo '*/15 * * * * root /usr/local/sbin/course-backup' >/etc/cron.d/course-backup
chmod 644 /etc/cron.d/course-backup
/usr/local/sbin/course-backup
curl --retry 8 --retry-all-errors --retry-delay 2 -fsS "https://$address/health/ready/"
