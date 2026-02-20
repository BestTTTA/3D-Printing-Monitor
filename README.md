# 3D Printer Monitor

Klipper / Moonraker WebSocket monitor พร้อมแจ้งเตือน LINE Messaging API
มี Web UI สำหรับตั้งค่า config และ version history ผ่านเบราว์เซอร์

---

## สารบัญ

- [โครงสร้างโปรเจค](#โครงสร้างโปรเจค)
- [รันแบบ Local (Development)](#รันแบบ-local-development)
- [Web Config UI](#web-config-ui)
- [Deploy บน Ubuntu Server](#deploy-บน-ubuntu-server)
  - [วิธีที่ 1 — Docker Compose (แนะนำ)](#วิธีที่-1--docker-compose-แนะนำ)
  - [วิธีที่ 2 — systemd (bare metal)](#วิธีที่-2--systemd-bare-metal)
- [การ Manage Config ผ่าน Web UI](#การ-manage-config-ผ่าน-web-ui)
- [ตั้งค่า .env ด้วยมือ](#ตั้งค่า-env-ด้วยมือ)
- [Troubleshooting](#troubleshooting)

---

## โครงสร้างโปรเจค

```
3D-monitor/
├── monitor.py          # Main monitor (WebSocket → LINE alert)
├── web_config.py       # Web Config UI (Flask)
├── templates/
│   └── index.html      # Single-page config UI
├── .env                # Active config (สร้างจาก .env.example)
├── .env.example        # Template ค่า config
├── config.db           # SQLite version history (สร้างอัตโนมัติ)
├── requirements.txt
├── Dockerfile          # สำหรับ monitor.py
└── docker-compose.yml
```

---

## รันแบบ Local (Development)

### 1. Clone และติดตั้ง dependencies

```bash
git clone <repo-url>
cd 3D-monitor

python -m venv .venv
source .venv/bin/activate        # Linux / macOS
# .venv\Scripts\activate         # Windows

pip install -r requirements.txt
```

### 2. สร้าง .env

```bash
cp .env.example .env
# แก้ไขค่าต่าง ๆ ใน .env ให้ตรงกับ setup ของคุณ
```

### 3. รัน monitor

```bash
python monitor.py
```

### 4. รัน Web Config UI (แยก terminal)

```bash
python web_config.py
# เปิด http://localhost:5000
```

> **หมายเหตุ:** หลังกด **Activate** ใน Web UI แล้วต้อง restart `monitor.py`
> เพื่อให้โหลด .env ใหม่

---

## Web Config UI

เปิด `http://<server-ip>:5000` ในเบราว์เซอร์

| ฟีเจอร์ | วิธีใช้ |
|---|---|
| **Save Draft** | บันทึก config ลง SQLite โดยไม่เขียน .env |
| **Save & Activate** | บันทึก + เขียน .env ทันที |
| **Load** | โหลด version เก่ากลับเข้า form (ไม่ reload หน้า) |
| **View** | Preview config ทุก field — field ที่ต่างจาก .env ปัจจุบันจะเป็น amber |
| **Activate** | เปิดใช้ version จาก history → เขียน .env |
| **Delete** | ลบ version (ไม่สามารถลบ version ที่กำลัง active) |

> หลัง Activate ทุกครั้ง ต้อง **restart monitor** เพื่อให้ config มีผล

---

## Deploy บน Ubuntu Server

### ข้อกำหนดเบื้องต้น

- Ubuntu 22.04 / 24.04
- เปิด port `5000` (Web UI) และ `80`/`443` ถ้าใช้ reverse proxy

---

### วิธีที่ 1 — Docker Compose (แนะนำ)

#### ติดตั้ง Docker

```bash
sudo apt update && sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker $USER   # logout แล้ว login ใหม่
```

#### Clone และตั้งค่า

```bash
cd ~
git clone <repo-url> 3D-monitor
cd 3D-monitor
cp .env.example .env
nano .env   # แก้ไขค่าให้ครบ
```

#### ปรับ docker-compose.yml เพิ่ม web_config

แก้ไขไฟล์ `docker-compose.yml`:

```yaml
services:
  printer-monitor:
    build:
      context: .
      dockerfile: Dockerfile
    restart: unless-stopped
    env_file: .env
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"

  web-config:
    build:
      context: .
      dockerfile: Dockerfile.web
    restart: unless-stopped
    ports:
      - "5000:5000"
    volumes:
      - ./.env:/app/.env
      - ./config.db:/app/config.db
    logging:
      driver: json-file
      options:
        max-size: "5m"
        max-file: "2"
```

สร้าง `Dockerfile.web`:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY web_config.py .
COPY templates/ templates/
ENV PYTHONUNBUFFERED=1
CMD ["python", "web_config.py"]
```

#### รัน

```bash
docker compose up -d --build
docker compose ps           # ดู status
docker compose logs -f      # ดู log realtime
```

#### คำสั่งที่ใช้บ่อย

```bash
# ดู log เฉพาะ service
docker compose logs -f printer-monitor
docker compose logs -f web-config

# Restart หลัง activate config ใหม่
docker compose restart printer-monitor

# Stop ทั้งหมด
docker compose down

# Rebuild หลัง code เปลี่ยน
docker compose up -d --build
```

---

### วิธีที่ 2 — systemd (bare metal)

ใช้เมื่อไม่ต้องการ Docker หรือรันบนเครื่องเดิมกับ Klipper

#### ติดตั้ง Python และ dependencies

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv python3-pip git

cd ~
git clone <repo-url> 3D-monitor
cd 3D-monitor

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
nano .env
```

#### สร้าง systemd service — monitor

```bash
sudo nano /etc/systemd/system/printer-monitor.service
```

```ini
[Unit]
Description=3D Printer Monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/3D-monitor
ExecStart=/home/YOUR_USERNAME/3D-monitor/.venv/bin/python monitor.py
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

#### สร้าง systemd service — web config

```bash
sudo nano /etc/systemd/system/printer-web-config.service
```

```ini
[Unit]
Description=3D Printer Web Config UI
After=network.target

[Service]
Type=simple
User=YOUR_USERNAME
WorkingDirectory=/home/YOUR_USERNAME/3D-monitor
ExecStart=/home/YOUR_USERNAME/3D-monitor/.venv/bin/python web_config.py
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

> แทน `YOUR_USERNAME` ด้วย username จริง (ดูด้วย `whoami`)

#### เปิดใช้งาน

```bash
sudo systemctl daemon-reload

# Monitor
sudo systemctl enable printer-monitor
sudo systemctl start printer-monitor

# Web Config UI
sudo systemctl enable printer-web-config
sudo systemctl start printer-web-config
```

#### คำสั่งที่ใช้บ่อย

```bash
# ดู status
sudo systemctl status printer-monitor
sudo systemctl status printer-web-config

# ดู log realtime
sudo journalctl -u printer-monitor -f
sudo journalctl -u printer-web-config -f

# Restart หลัง activate config ใหม่
sudo systemctl restart printer-monitor

# Reload หลัง .env เปลี่ยน (แบบไม่ restart service อื่น)
sudo systemctl restart printer-monitor
```

---

## การ Manage Config ผ่าน Web UI

### Workflow ปกติ

```
1. เปิด http://<server-ip>:5000
2. แก้ไข config ใน form
3. กด "Save Draft"  → ทดสอบ / เก็บไว้ก่อน
   หรือ
   กด "Save & Activate" → เขียน .env ทันที
4. Restart monitor เพื่อใช้ config ใหม่
```

### Rollback version เก่า

```
1. เปิด Web UI
2. ใน History panel → กด "View" ดู diff กับ .env ปัจจุบัน
3. กด "Activate" บน version ที่ต้องการ
4. Restart monitor
```

### Restart monitor หลัง Activate

```bash
# Docker
docker compose restart printer-monitor

# systemd
sudo systemctl restart printer-monitor
```

---

## ตั้งค่า .env ด้วยมือ

ดู `.env.example` เป็น reference:

```bash
# ── Printer ──────────────────────────────────────────────────────
WS_URL=wss://your-moonraker-host/websocket?token=TOKEN

# ── LINE Messaging API ────────────────────────────────────────────
LINE_CHANNEL_ACCESS_TOKEN=your_token
LINE_TARGET_ID=Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# ── Filament ─────────────────────────────────────────────────────
SPOOL_SIZE_G=1000
SPOOL_USED_BEFORE_G=0
FILAMENT_DIAMETER_MM=1.75
FILAMENT_DENSITY_G_CM3=1.24   # PLA=1.24, ABS=1.04, PETG=1.27, TPU=1.21
MATERIAL=PLA
FILAMENT_SENSOR_NAME=runout_sensor

# ── Alert Thresholds ──────────────────────────────────────────────
ALERT_FILAMENT_MIN_G=100
ALERT_BED_TEMP_DROP_C=5
ALERT_NOZZLE_TEMP_DROP_C=10
ALERT_PRINT_ONLY=true
ALERT_COOLDOWN_MINUTES=5
```

---

## Troubleshooting

### monitor.py ไม่ start / crash ทันที

```bash
# ดู error message
sudo journalctl -u printer-monitor -n 50 --no-pager
# หรือ
docker compose logs printer-monitor
```

สาเหตุที่พบบ่อย:
- `WS_URL` ไม่ถูกต้องหรือ Moonraker ยังไม่พร้อม
- `.env` ไม่มีหรือ key ที่จำเป็นว่างอยู่

### Web UI เข้าไม่ได้

```bash
# ตรวจ port
sudo ss -tlnp | grep 5000

# ตรวจ firewall
sudo ufw status
sudo ufw allow 5000/tcp   # เปิด port ถ้าจำเป็น
```

### config.db permission error

```bash
ls -la ~/3D-monitor/config.db
# ถ้าเป็น root ให้เปลี่ยน owner
sudo chown $USER:$USER ~/3D-monitor/config.db
```

### Docker — .env ไม่ถูกอัพเดทหลัง Activate

Web Config UI เขียน `.env` บน host โดยตรงผ่าน volume mount
ต้อง restart service เพื่อให้ monitor โหลด .env ใหม่:

```bash
docker compose restart printer-monitor
```

### ดู log ย้อนหลัง (Docker)

```bash
# 100 บรรทัดล่าสุด
docker compose logs --tail=100 printer-monitor

# ช่วงเวลา
docker compose logs --since="2025-01-01T00:00:00" printer-monitor
```
