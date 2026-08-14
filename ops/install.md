# Host preparation & bring-up (TDD §18)

Target: Ubuntu 24.04 LTS, single on-site GPU server (8-core CPU, 32 GB RAM,
NVIDIA GPU ≥ 16 GB, 2 TB NVMe at `/data`).

## 1. Host prep

```bash
# NVIDIA driver + container toolkit
sudo apt install -y nvidia-driver-550 nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker

# Time sync (FR-704): chrony against the LAN/NTP source
sudo apt install -y chrony && sudo systemctl enable --now chrony

# Media volume
sudo mkdir -p /data && sudo chown 10001:10001 /data
```

## 2. Network isolation (NFR-501 — mandatory, no auth exists in MVP)

Dashboard, API, streams, and uploads must be reachable ONLY from the
operator subnet. Example (ufw):

```bash
sudo ufw default deny incoming
sudo ufw allow from <operator-subnet>/24 to any port 80 proto tcp
sudo ufw allow from <operator-subnet>/24 to any port 8080 proto tcp
sudo ufw enable
```

Verification from a non-operator subnet is a release checklist item (TDD §19.6).

## 3. Bring-up

```bash
cp .env.example .env         # set POSTGRES_PASSWORD etc.
# Pre-create the media root OWNED BY uid 10001 (containers are non-root); a
# root-owned bind mount auto-created by Docker breaks all media writes:
mkdir -p "$(grep ^MEDIA_ROOT .env | cut -d= -f2)" 2>/dev/null || mkdir -p data
sudo chown 10001:10001 "$(grep ^MEDIA_ROOT .env | cut -d= -f2 || echo data)"
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build
```

Then open the dashboard → add cameras → calibrate zones (loading-zone polygon
+ vehicle-bed band per camera) → verify the live overlay. The bring-up model
is auto-active with its banner; schedule TDD §14 training to replace it.

## 4. Logs, upgrades, backups

- Logs: JSON to `/data/logs/<service>/`, 14-day rotation.
- Upgrade: `git pull && docker compose up -d --build` (Alembic migrations run
  on api start).
- Backups: nightly `ops/backup.sh` via cron — `pg_dump` + config → 
  `/data/backups/`, 7-day rotation.

```cron
30 1 * * * /srv/sackdetection/ops/backup.sh >> /data/logs/backup.log 2>&1
```
