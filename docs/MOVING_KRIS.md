# Moving KRIS AI (Windows ↔ Linux Server / Oracle Cloud / Home Server)

KRIS uses the exact same code and data folder on Windows and Linux (including ARM64 servers such as Oracle Cloud Always Free Ubuntu 24.04). Follow these steps to move your data, settings, and service cleanly.

---

## 1. Back up on Windows

1. Stop KRIS if it is running (`taskkill /IM pythonw.exe /F` or quit the terminal).
2. Create a backup or copy your files:
   - Run `/backup` inside KRIS to create a zip of `kris_personal.db`, `kris_memory.db`, and `uploads/`, **or**
   - Copy the whole `data/` folder (which contains all SQLite databases, `logs/`, `uploads/`, `models/`, `tls/`, and `phone.json`) **plus** your `.env` file.
   - Keep `.env` and `data/` private: they contain your API keys, chats, notes, and unencrypted databases.

---

## 2. Install KRIS on Linux (Ubuntu 24.04 ARM64 / x86_64)

1. Ensure Python 3.11+ and `venv` support are installed:
   ```bash
   sudo apt update
   sudo apt install -y python3 python3-venv git
   ```
2. Clone or copy the repository into `/home/ubuntu/kris` (or your chosen directory):
   ```bash
   cd /home/ubuntu
   git clone <your-repo-url> kris
   cd kris
   ```
3. Run the installer as your normal user (it never calls `sudo`):
   ```bash
   chmod +x scripts/linux/*.sh
   ./scripts/linux/install.sh
   ```

---

## 3. Install Ollama on Linux ARM64 and Pull a Model

1. Install Ollama:
   ```bash
   curl -fsSL https://ollama.com/install.sh | sh
   ```
2. Verify the service is running:
   ```bash
   systemctl status ollama
   ```
3. Pull your chat (and optional tool/research) models:
   ```bash
   ollama pull qwen3.5:4b-q4_K_M
   ```
   *(If you run on an ARM64 Ampere A1 instance with 24 GB RAM and no GPU, `qwen3.5:4b-q4_K_M` or larger quantized models run comfortably in CPU RAM.)*

---

## 4. Copy Your Data and Configure `.env`

1. Copy your backed-up `data/` folder and `.env` file to `/home/ubuntu/kris/` (for example using `scp` or `rsync` over SSH/Tailscale).
2. If you want `data/` stored somewhere else (such as an attached block volume `/mnt/kris-data`), set `KRIS_DATA_DIR` in `.env`:
   ```dotenv
   KRIS_DATA_DIR=/mnt/kris-data
   ```
   Every database (`kris_memory.db`, `kris_personal.db`, `kris_digest.db`, `kris_research.db`), `logs/`, `uploads/`, `models/`, `tls/`, and `phone.json` will live inside `KRIS_DATA_DIR`.
3. Update `.env` for headless Linux:
   ```dotenv
   KRIS_HEADLESS=true
   AI_PROVIDER=ollama
   AI_MODEL=qwen3.5:4b-q4_K_M
   ```
   *(Note: Windows-only `/allow D:\Documents` document folders from Windows won't exist on Linux; add Linux folders with `/allow /home/ubuntu/docs` if needed.)*

---

## 5. Run Manually or Install the `systemd` Service

- **Run manually:**
  ```bash
  ./scripts/linux/start.sh
  # To stop:
  ./scripts/linux/stop.sh
  ```
- **Run as a systemd service (auto-start on boot):**
  1. Review `scripts/linux/kris.service` and adjust `User`, `WorkingDirectory`, or `ExecStart` if your path differs from `/home/ubuntu/kris`.
  2. Install and start the unit:
     ```bash
     sudo cp /home/ubuntu/kris/scripts/linux/kris.service /etc/systemd/system/kris.service
     sudo systemctl daemon-reload
     sudo systemctl enable --now kris
     ```
  3. Inspect status and logs:
     ```bash
     sudo systemctl status kris
     journalctl -u kris -f
     ```

---

## 6. Expose Safely via Tailscale Serve (No Open Firewall Ports)

KRIS always binds strictly to `127.0.0.1:9123`. Do **not** open port `9123` in Oracle Cloud Security Lists or UFW. Use Tailscale Serve instead:

1. Install and sign in to Tailscale on the server:
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```
2. Find your server's Tailscale DNS name (e.g. `kris-server.tail1234.ts.net`):
   ```bash
   tailscale status
   ```
3. **Set your login password first** (required before any remote Tailscale request is accepted):
   ```bash
   ./scripts/linux/set_password.sh
   ```
4. Add your Tailscale hostname to `.env` and restart KRIS:
   ```dotenv
   KRIS_ALLOWED_HOSTS=kris-server.tail1234.ts.net
   ```
   ```bash
   sudo systemctl restart kris
   ```
5. Enable Tailscale Serve (forwards `https://kris-server.tail1234.ts.net` → `http://127.0.0.1:9123` with automatic HTTPS certificates):
   ```bash
   sudo tailscale serve --bg 9123
   ```

---

## 7. Open KRIS from Your Laptop or Phone

1. Make sure Tailscale is connected on your laptop or phone (on the same tailnet).
2. Open `https://kris-server.tail1234.ts.net/` in your browser.
3. Log in with the password you set in `set_password.sh`. Your session cookie is `Secure`, `HttpOnly`, and `SameSite=Strict`, and wrong passwords trigger automatic lockouts.
4. On mobile, use your browser menu → **Add to Home screen** to pin KRIS like an app.

---

## 8. Moving Back to a Home Server (or Windows) Later

Because KRIS keeps all state inside `KRIS_DATA_DIR` (default `data/`):

1. Stop KRIS on the cloud server (`sudo systemctl stop kris`).
2. Copy the `data/` folder (or `$KRIS_DATA_DIR`) and `.env` to your new home Linux server or Windows PC.
3. On the new machine:
   - Run `./scripts/linux/install.sh` (Linux) or set up the Windows venv.
   - Update `KRIS_DATA_DIR`, `KRIS_HEADLESS`, and `KRIS_ALLOWED_HOSTS` in `.env` for the new machine.
   - Start KRIS and optionally point `tailscale serve --bg 9123` on the new host.
