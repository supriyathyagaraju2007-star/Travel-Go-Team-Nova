#!/usr/bin/env bash
# Travel Go — Amazon EC2 Bootstrap & Deployment Script (Amazon Linux 2023 / Ubuntu 22.04+)
# Prerequisites:
#   1. Attach IAM Instance Profile containing aws/iam-policy.json (no access keys needed!)
#   2. Create DynamoDB tables (see README.md) and SNS topic TravelGo-Notifications
#   3. Open inbound TCP 80 (or 5000 if testing directly) in EC2 Security Group
set -euo pipefail

APP_DIR="/opt/travel-go"
AWS_REGION="${AWS_REGION:-us-east-1}"
SNS_TOPIC_ARN="${SNS_TOPIC_ARN:-}"

echo "==> Installing system dependencies..."
if command -v dnf >/dev/null 2>&1; then
  sudo dnf update -y
  sudo dnf install -y python3 python3-pip nginx
elif command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update -y
  sudo apt-get install -y python3 python3-venv python3-pip nginx
fi

echo "==> Creating virtual environment and installing requirements..."
cd "$APP_DIR"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "==> Creating environment file /etc/travel-go.env..."
if [ ! -f /etc/travel-go.env ]; then
  SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  sudo tee /etc/travel-go.env >/dev/null <<EOF
STORAGE_MODE=aws
FLASK_ENV=production
PORT=5000
FLASK_SECRET_KEY=${SECRET_KEY}
AWS_REGION=${AWS_REGION}
DDB_USERS_TABLE=TravelGo_Users
DDB_LISTINGS_TABLE=TravelGo_Listings
DDB_BOOKINGS_TABLE=TravelGo_Bookings
DDB_NOTIFICATIONS_TABLE=TravelGo_Notifications
DDB_REVIEWS_TABLE=TravelGo_Reviews
SNS_TOPIC_ARN=${SNS_TOPIC_ARN}
EOF
  sudo chmod 600 /etc/travel-go.env
fi

echo "==> Configuring systemd service..."
sudo tee /etc/systemd/system/travel-go.service >/dev/null <<EOF
[Unit]
Description=Travel Go Flask Cloud Booking Platform
After=network.target

[Service]
Type=simple
User=${USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=/etc/travel-go.env
ExecStart=${APP_DIR}/.venv/bin/gunicorn --workers 3 --bind 127.0.0.1:5000 app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo "==> Configuring Nginx reverse proxy..."
sudo tee /etc/nginx/conf.d/travel-go.conf >/dev/null <<'EOF'
server {
    listen 80;
    server_name _;

    location /static/ {
        alias /opt/travel-go/static/;
        expires 7d;
        add_header Cache-Control "public, immutable";
    }

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
    }
}
EOF

sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now travel-go
sudo systemctl enable --now nginx
sudo systemctl restart nginx

echo "==> Travel Go deployed! Verify with: curl http://127.0.0.1/api/health"
