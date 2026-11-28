#!/bin/bash
# Serves /srv/clips over HTTPS at a secret link so vidIQ can import clips for scheduled posts.
set -e
HOST="$(curl -s4 https://ifconfig.me | tr . -).sslip.io"
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq caddy
mkdir -p /srv/clips && chmod 755 /srv/clips
TOK_FILE=/root/clipping-factory/.clips_token
[ -s "$TOK_FILE" ] || openssl rand -hex 10 > "$TOK_FILE"
TOK=$(cat "$TOK_FILE")
sed "s/HOST/$HOST/; s/TOKEN/$TOK/" /root/clipping-factory/deploy/Caddyfile.example > /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl restart caddy
echo '{"ok":1}' > /srv/clips/ping.json
for i in $(seq 1 12); do
  if curl -fsS "https://$HOST/$TOK/ping.json"; then echo; echo "LINK=https://$HOST/$TOK/clips.json"; exit 0; fi
  sleep 5
done
echo "HTTPS not ready yet"; journalctl -u caddy -n 20 --no-pager
