"""Phone access over the home network: password, login sessions, HTTPS certificate.

Phone access is OFF until the user sets a password on the PC (terminal only) and switches
it on. The phone entrance is a separate HTTPS server that:
- accepts connections only from private (home-network) addresses,
- requires a login; passwords are stored only as a salted scrypt hash,
- slows down password guessing with per-address and overall lockouts,
- uses a certificate generated on this PC.

Set the password:  venv\\Scripts\\python -m app.web.phone set-password
"""

from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Optional

MIN_PASSWORD_LENGTH = 8
SESSION_DAYS = 30
MAX_FAILS_PER_ADDRESS = 5        # then that address waits LOCK_SECONDS
MAX_FAILS_OVERALL = 20           # then every login waits LOCK_SECONDS (someone is guessing)
FAIL_WINDOW_SECONDS = 15 * 60
LOCK_SECONDS = 15 * 60
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
# Home-network ranges (RFC 1918, IPv6 unique-local and link-local) plus this PC itself
_HOME_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8",
    "fc00::/7", "fe80::/10", "::1/128")]


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)


def _session_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # only hashes of session tokens are stored


def is_private_client(address: str) -> bool:
    """True for home-network (and this PC's own) addresses; false for anything on the internet."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in network for network in _HOME_NETWORKS if network.version == ip.version)


def lan_addresses() -> list[str]:
    """This PC's private IPv4 addresses (looked up locally; nothing is sent on the network)."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if is_private_client(ip) and not ipaddress.ip_address(ip).is_loopback:
                found.add(ip)
    except OSError:
        pass
    return sorted(found)


class PhoneAuth:
    """Password, on/off switch and login sessions, stored in one small JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._mtime = None
        self._data: dict = {}
        self._reload()

    def _reload(self) -> None:
        """Pick up changes made by the set-password command while Kris is running."""
        try:
            mtime = self.path.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime == self._mtime:
            return
        self._mtime = mtime
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self._data = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data), encoding="utf-8")
        tmp.replace(self.path)
        self._mtime = self.path.stat().st_mtime_ns

    # ---- password and switch -------------------------------------------------
    def has_password(self) -> bool:
        self._reload()
        return bool(self._data.get("hash"))

    def set_password(self, password: str) -> None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
        salt = secrets.token_bytes(16)
        with self._lock:
            self._data.update(salt=salt.hex(), hash=_hash_password(password, salt).hex(), sessions={})
            self._save()  # a new password signs out every phone

    @property
    def enabled(self) -> bool:
        return bool(self._data.get("enabled")) and self.has_password()

    def set_enabled(self, on: bool) -> None:
        if on and not self.has_password():
            raise ValueError("Set a phone password first.")
        with self._lock:
            self._data["enabled"] = bool(on)
            if not on:
                self._data["sessions"] = {}  # switching off signs everyone out
            self._save()

    # ---- login -----------------------------------------------------------------
    def _check(self, password: str) -> bool:
        salt, stored = bytes.fromhex(self._data["salt"]), bytes.fromhex(self._data["hash"])
        return hmac.compare_digest(_hash_password(password, salt), stored)

    def login(self, address: str, password: str, now: Optional[float] = None) -> tuple[Optional[str], str]:
        """Returns (session token, "") on success or (None, reason)."""
        now = time.time() if now is None else now
        with self._lock:
            if not self.has_password():
                return None, "Phone access is not set up."
            wait = max(self._locked_until.get(address, 0), self._locked_until.get("*", 0)) - now
            if wait > 0:
                return None, f"Too many wrong passwords. Try again in {int(wait // 60) + 1} minutes."
            if not self._check(password):
                for key, limit in ((address, MAX_FAILS_PER_ADDRESS), ("*", MAX_FAILS_OVERALL)):
                    recent = [t for t in self._fails.get(key, []) if now - t < FAIL_WINDOW_SECONDS] + [now]
                    self._fails[key] = recent
                    if len(recent) >= limit:
                        self._locked_until[key] = now + LOCK_SECONDS
                        self._fails[key] = []
                return None, "Wrong password."
            self._fails.pop(address, None)
            token = secrets.token_urlsafe(32)
            sessions = {k: v for k, v in self._data.get("sessions", {}).items() if v > now}
            sessions[_session_key(token)] = now + SESSION_DAYS * 86400
            self._data["sessions"] = sessions
            self._save()
            return token, ""

    def session_ok(self, token: Optional[str], now: Optional[float] = None) -> bool:
        if not token:
            return False
        now = time.time() if now is None else now
        with self._lock:
            return self._data.get("sessions", {}).get(_session_key(token), 0) > now

    def logout(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock:
            if self._data.get("sessions", {}).pop(_session_key(token), None) is not None:
                self._save()


def ensure_certificate(tls_dir: Path, addresses: list[str]) -> tuple[Path, Path]:
    """A self-signed HTTPS certificate for this PC's addresses; made again if the addresses change."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    tls_dir = Path(tls_dir)
    cert_path, key_path = tls_dir / "kris-phone.crt", tls_dir / "kris-phone.key"
    hostname = socket.gethostname()
    wanted = {ipaddress.ip_address(a) for a in addresses}
    if cert_path.is_file() and key_path.is_file():
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        not_expired = cert.not_valid_after_utc > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7)
        if wanted <= set(san.get_values_for_type(x509.IPAddress)) and not_expired:
            return cert_path, key_path

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Kris on {hostname}")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=825))  # phones reject longer-lived certificates
        .add_extension(x509.SubjectAlternativeName(
            [x509.DNSName(hostname), x509.DNSName(f"{hostname}.local")]
            + [x509.IPAddress(ip) for ip in sorted(wanted, key=str)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    tls_dir.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


class PhoneAccess:
    """Starts and stops the HTTPS phone entrance while Kris is running (/phone on | off)."""

    def __init__(self, app, auth: PhoneAuth, tls_dir: Path, port: int) -> None:
        self.app, self.auth, self.tls_dir, self.port = app, auth, Path(tls_dir), port
        self._server = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._server is not None

    def start(self) -> None:
        from app.web.server import create_phone_server

        with self._lock:
            if self._server is not None:
                return
            cert, key = ensure_certificate(self.tls_dir, lan_addresses())
            self._server = create_phone_server(self.app, self.port, self.auth, cert, key)
            threading.Thread(target=self._server.serve_forever, name="kris-phone", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
                self._server = None

    def command(self, arg: str) -> str:
        """Handle '/phone', '/phone on' and '/phone off' from the chat."""
        arg = arg.strip().lower()
        if not self.auth.has_password():
            return ("Phone access needs a password first. On this PC, double-click "
                    "'Set Kris phone password.bat' in the Kris folder, then type /phone on.")
        try:
            if arg == "on":
                self.auth.set_enabled(True)
                self.start()
            elif arg == "off":
                self.auth.set_enabled(False)
                self.stop()
                return "Phone access is OFF. Phones have been signed out."
            elif arg:
                return "Usage: /phone, /phone on or /phone off"
        except OSError as exc:
            return f"Could not start phone access: {exc}"
        if not self.running:
            return "Phone access is OFF. Type /phone on to use Kris from your phone on your home Wi-Fi."
        urls = "\n".join(f"  https://{ip}:{self.port}" for ip in lan_addresses()) or "  (no home network found)"
        return ("Phone access is ON (home Wi-Fi only, password required).\n"
                f"On your phone, connected to the same Wi-Fi, open:\n{urls}\n"
                "Your phone will warn about the certificate the first time: it was made by this PC, "
                "so it is safe to continue. If the page does not load, allow Kris through Windows Firewall "
                "for Private networks. Type /phone off to switch it off.")


def default_auth_path() -> Path:
    from app.core.config import resolve_data_dir

    return resolve_data_dir() / "phone.json"


def _cli(argv: list[str]) -> int:
    """Terminal helper, so the password is never typed into the chat (or saved in its history)."""
    if argv[:1] != ["set-password"]:
        print("Usage: python -m app.web.phone set-password")
        return 2
    try:
        from app.core.config import get_settings

        get_settings()  # loads .env so KRIS_DATA_DIR is respected
    except Exception:
        pass
    auth = PhoneAuth(default_auth_path())
    first = getpass.getpass(f"New phone password for Kris (at least {MIN_PASSWORD_LENGTH} characters): ")
    if getpass.getpass("Type it again: ") != first:
        print("The two passwords are different. Nothing changed.")
        return 1
    try:
        auth.set_password(first)
    except ValueError as exc:
        print(exc)
        return 1
    print("Saved. Any phone that was logged in must log in again.")
    print("Turn phone access on in Kris with:  /phone on")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
