# KRIS home server setup (desktop PC, always on)

Goal: KRIS runs on the desktop all day, starts by itself after a power cut or Windows update, and you can use it
from your phone or laptop anywhere — without renting a server and without opening ports on your router.

Desktop: Ryzen 5 5600X, ASUS B550M board, 16 GB RAM, GTX 1650 4 GB.

Do the parts in order. Each part ends with a quick check.

---

## Part 1 — Put KRIS on the desktop

Skip this part if KRIS is already installed on the desktop.

1. Install on the desktop: **Python 3.11**, **Git**, **Ollama**, and (only if you use `/deep`) **Node.js** for OmniRoute.
2. Get the code from your private GitHub backup (PowerShell):
   ```powershell
   cd D:\
   git clone https://github.com/sreekrishnanTI/kris-ai.git "Kris AI"
   cd "D:\Kris AI"
   py -3.11 -m venv venv
   venv\Scripts\python -m pip install -r requirements.txt
   ```
3. Copy these from the laptop to the desktop (USB drive or over the network). They are **not** on GitHub on purpose:
   - `D:\Kris AI\.env` — your settings and keys
   - `D:\Kris AI\data\` — memory, chats, reminders, voice models (Whisper, Kokoro, Malayalam voice)
4. Download the same Ollama models on the desktop:
   ```powershell
   ollama pull qwen3.5:4b-q4_K_M
   ollama pull qwen3.5:2b-q4_K_M
   ```
5. Stop KRIS on the laptop (⏻ → Turn off Kris) so only one copy is in use. Two copies with separate data would
   drift apart.

**Check:** double-click `Start Kris.bat` on the desktop → KRIS opens, your old chats and reminders are there.
Run the tests once: `venv\Scripts\python -m unittest discover tests` (all OK, 1 skipped).

---

## Part 2 — Turn on by itself after a power cut (BIOS)

1. Restart the desktop and press **Delete** (or F2) repeatedly while it starts → ASUS BIOS opens.
2. Press **F7** for Advanced Mode.
3. Go to **Advanced → APM Configuration**.
4. Set **Restore AC Power Loss** = **Power On**.
5. Leave **ErP Ready** = **Disabled**.
6. Press **F10** → Save & Exit.

Menu names can differ slightly between BIOS versions; look for "AC Power Loss" or "Restore on AC Power Loss".

**Check:** shut Windows down, switch off the plug at the wall for 10 seconds, switch it on → the PC starts by itself.

---

## Part 3 — Windows never sleeps, and signs in by itself

KRIS starts when you sign in, so after a restart Windows must sign in without you.

### 3a. No sleep (PowerShell **as administrator**)
```powershell
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /hibernate off
```
The screen may still turn off — that is fine and saves power.

### 3b. Automatic sign-in
1. Press Win+R, type `netplwiz`, Enter.
2. Untick **"Users must enter a user name and password to use this computer"**, then OK and type your Windows
   password when asked.
   - If that tick box is missing: Settings → Accounts → Sign-in options → turn **off** "For improved security,
     only allow Windows Hello sign-in", then try again.

**Trade-off:** anyone who can touch the desktop gets in without a password. At home that is usually acceptable;
if not, skip 3b and sign in by hand after each restart (KRIS then starts at that moment).

### 3c. Updates restart at night, not mid-use
Settings → Windows Update → Advanced options → **Active hours** → set to when you use the PC (for example
8:00–23:00). Restarts are fine: the PC signs in again and KRIS starts again.

**Check:** restart Windows → it reaches the desktop without asking for a password.

---

## Part 4 — Start everything automatically

### 4a. Ollama
The Ollama installer already adds itself to start at sign-in (the llama icon near the clock). Check it is there
after a restart. If not: open Ollama once, then Task Manager → Startup apps → Ollama → Enabled.

### 4b. KRIS
```powershell
cd "D:\Kris AI"
powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1
```
This adds one shortcut to your Startup folder. KRIS then runs in the background without a window.
To undo: the same command with `-Remove`.

### 4c. OmniRoute (only if you use `/deep` or the cloud brain in Live mode)
This adds a Startup shortcut that runs OmniRoute minimised from your user folder (not from the KRIS folder, so it
never reads KRIS's `.env`):
```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\OmniRoute.lnk")
$s.TargetPath = "$env:ComSpec"
$s.Arguments = "/c omniroute"
$s.WorkingDirectory = $env:USERPROFILE
$s.WindowStyle = 7
$s.Save()
```
To undo: delete `OmniRoute.lnk` from the Startup folder (Win+R → `shell:startup`).
Keep `C:\Users\<you>\.omniroute\.env` with `OMNIROUTE_SERVER_HOST=127.0.0.1` so OmniRoute only accepts this PC.
To update OmniRoute later: close its window, run `npm install -g omniroute@latest`, sign out and in again.

**Check:** restart Windows, wait one minute, open http://127.0.0.1:9123/ → KRIS answers. If you use `/deep`,
send one `/deep` question.

---

## Part 5 — Use KRIS from anywhere (Tailscale)

Tailscale makes a private network between your own devices. Nothing is opened on your router, and only devices
signed in to **your** Tailscale account can reach KRIS. The free personal plan is enough.

1. Install **Tailscale** on the desktop (tailscale.com/download) and sign in.
   In the Tailscale admin page (login.tailscale.com → Machines), open the desktop's menu and choose
   **Disable key expiry**, so it does not log itself out after some months.
2. Install the Tailscale app on your **phone** (and laptop) and sign in with the **same** account.
3. On the desktop, set KRIS's login password (if you have not already): double-click
   **`Set Kris phone password.bat`** (at least 8 characters, typed only in that window).
   KRIS refuses all remote requests until a password exists.
4. Find the desktop's Tailscale name:
   ```powershell
   tailscale status
   ```
   It looks like `desktop-name.tail1234.ts.net` (full name also shown in the admin page under the machine).
5. Add **this line** to `.env` on the desktop (you edit `.env` yourself), then ⏻ → Restart Kris:
   ```
   KRIS_ALLOWED_HOSTS=desktop-name.tail1234.ts.net
   ```
6. Turn on Tailscale Serve (gives KRIS a private `https://` address with a real certificate):
   ```powershell
   tailscale serve --bg 9123
   ```
   If it asks you to enable HTTPS / Serve for your tailnet, follow the link it prints once. `--bg` keeps it
   working after restarts.

**Check:** on the phone, switch Wi-Fi **off** (use mobile data), keep Tailscale on, open
`https://desktop-name.tail1234.ts.net/` → KRIS login page → your password → KRIS.
Add it to the home screen (Chrome menu → Add to Home screen) for an app icon.

The home-Wi-Fi phone entrance (`/phone on`, port 9124) still works too; with Tailscale you do not need it.

---

## Part 6 — Power protection (recommended)

A small **UPS** (600–1000 VA, line-interactive) keeps the desktop running through short cuts and lets it shut
down cleanly in long ones. The desktop with KRIS idle uses roughly 60–100 W, more while answering.
Without a UPS, Part 2 still brings everything back after power returns — you only lose the answer that was in
progress.

---

## Final test — pull the plug

1. With everything set up, switch the desktop off at the wall (simulated power cut).
2. Switch the power back on.
3. Do nothing. After about 2 minutes, on your phone (mobile data + Tailscale), open the KRIS address.

KRIS should answer. If it does not, check in this order: did the PC turn on (Part 2) → did Windows sign in
(Part 3b) → is the llama icon there (4a) → does http://127.0.0.1:9123/ work on the desktop (4b) →
does `tailscale status` show the desktop online (Part 5).

---

## Safety notes

- KRIS still listens only on `127.0.0.1`; Tailscale Serve is the only way in from outside, and it needs your
  Tailscale account **and** the KRIS password.
- "Turn off Kris" works only from the desktop itself, never remotely; Restart works remotely.
- Never forward port 9123 or 20128 on your router.
- Back up regularly: `git push` for code (already set up), and copy `data\` + `.env` to a USB drive now and then —
  those are not on GitHub.
