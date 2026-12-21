# ServerWorld Cloud MinerU Service — VPS Deployment Guide (Ubuntu 22.04/24.04)

## 1. Copy `vps_mineru_service/` to your VPS
Upload `vps_mineru_service/` (including `app.py`, `normalizer.py`, `requirements.txt`) to `/opt/serverworld-mineru` on your VPS.

## 2. Create Python virtual environment & install dependencies
```bash
sudo apt update && sudo apt install -y python3-venv python3-pip nginx certbot python3-certbot-nginx
cd /opt/serverworld-mineru
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install mineru
```
*(In basic ONNX CPU mode, MinerU downloads lightweight models on first run; ensure at least **4 GB RAM** and **10–15 GB free disk**.)*

## 3. Create systemd service (`/etc/systemd/system/serverworld-mineru.service`)
Replace `CHANGE_ME_TO_A_STRONG_SECRET` with a random secret:
```ini
[Unit]
Description=ServerWorld Cloud MinerU Service
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/serverworld-mineru
Environment="MINERU_BIN=/opt/serverworld-mineru/.venv/bin/mineru"
Environment="MINERU_CLOUD_SECRET=CHANGE_ME_TO_A_STRONG_SECRET"
Environment="MINERU_TIMEOUT_SEC=120"
ExecStart=/opt/serverworld-mineru/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8787
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
Enable and start:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now serverworld-mineru
curl http://127.0.0.1:8787/health
```

## 4. Expose over HTTPS with Nginx + Certbot (e.g. `ai.serverworld.in`)
```nginx
server {
    listen 80;
    server_name ai.serverworld.in;
    client_max_body_size 30M;

    location / {
        proxy_pass http://127.0.0.1:8787;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```
```bash
sudo certbot --nginx -d ai.serverworld.in
```

## 5. Configure Supabase Secrets & Deploy `admin-ai-structure`
From `D:\serverworld\htdocs\exam`:
```bash
supabase secrets set MINERU_CLOUD_URL=https://ai.serverworld.in/structure MINERU_CLOUD_SECRET=CHANGE_ME_TO_A_STRONG_SECRET
supabase functions deploy admin-ai-structure
```

Once deployed, `serverworld.in/admin` will automatically route MinerU requests through `admin-ai-structure` to your VPS.
