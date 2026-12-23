"""DropLink — Local Wi-Fi File Transfer & Live Clipboard Sync.

Clean, native Windows desktop utility (zero external dependencies) for instant
file sharing and automatic two-way clipboard sync between Windows and Android
or any device on the same Wi-Fi network.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qs, quote, unquote, urlparse

from qr_gen import make_qr_matrix

APP_NAME = "DropLink"
APP_VERSION = "1.0.0"
DEFAULT_PORT = 8770


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def fmt_size(num_bytes: int) -> str:
    val = float(num_bytes)
    for u in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or u == "GB":
            return f"{val:.1f} {u}" if u != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num_bytes} B"


def parse_multipart_files(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type)
    if not m:
        return []
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    parts = body.split(b"--" + boundary)
    out: list[tuple[str, bytes]] = []
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep == -1:
            continue
        hdr = part[:sep].decode("utf-8", errors="replace")
        fn = re.search(r'filename="([^"]+)"', hdr)
        if fn:
            name = Path(fn.group(1)).name
            if name:
                out.append((name, part[sep + 4:]))
    return out


class DropState:
    def __init__(self, receive_dir: Path) -> None:
        self.receive_dir = receive_dir
        self.shared_files: dict[str, Path] = {}
        self.clipboard_text = ""
        self.clipboard_seq = 0
        self.clipboard_sender = ""
        self.pin_enabled = False
        self.pin_code = f"{secrets.randbelow(9000) + 1000}"
        self.lock = threading.Lock()
        self.on_log = None
        self.on_remote_clipboard = None

    def log(self, msg: str) -> None:
        if self.on_log:
            self.on_log(msg)

    def add_file(self, path: Path) -> str:
        with self.lock:
            tok = secrets.token_hex(6)
            self.shared_files[tok] = path
        self.log(f"Shared: {path.name} ({fmt_size(path.stat().st_size)})")
        return tok

    def remove_file(self, tok: str) -> None:
        with self.lock:
            p = self.shared_files.pop(tok, None)
        if p:
            self.log(f"Removed: {p.name}")

    def set_clipboard(self, text: str, sender: str) -> None:
        with self.lock:
            if text == self.clipboard_text:
                return
            self.clipboard_text = text
            self.clipboard_seq += 1
            self.clipboard_sender = sender
        self.log(f"Clipboard updated from {sender} ({len(text)} chars)")
        if sender != "PC" and self.on_remote_clipboard:
            self.on_remote_clipboard(text)


MOBILE_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>DropLink</title>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: #f3f4f6; color: #111827; padding: 14px; }
  .wrap { max-width: 620px; margin: 0 auto; }
  h1 { font-size: 1.25rem; margin: 0 0 12px; }
  .box { background: #fff; border: 1px solid #d1d5db; border-radius: 8px; padding: 14px; margin-bottom: 12px; }
  .box h2 { font-size: 0.95rem; margin: 0 0 10px; color: #374151; }
  .pick { display: block; border: 1px dashed #9ca3af; border-radius: 6px; padding: 18px; text-align: center; cursor: pointer; background: #f9fafb; }
  input[type=file] { display: none; }
  textarea, input[type=password] { width: 100%; border: 1px solid #d1d5db; border-radius: 6px; padding: 8px; font-size: 0.92rem; }
  button, a.btn { background: #0067c0; color: #fff; border: none; border-radius: 6px; padding: 8px 14px; font-size: 0.88rem; font-weight: 600; cursor: pointer; text-decoration: none; display: inline-block; }
  button.sec { background: #e5e7eb; color: #111827; }
  .row { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 0; border-bottom: 1px solid #e5e7eb; }
  .row:last-child { border-bottom: none; }
  .muted { font-size: 0.8rem; color: #6b7280; }
  .bar { display: flex; gap: 8px; margin-top: 8px; flex-wrap: wrap; align-items: center; }
</style>
</head>
<body>
<div class="wrap">
  <h1>DropLink — Local Wi-Fi Transfer</h1>

  <div id="pinBox" class="box" style="display:none;">
    <h2>Enter PIN</h2>
    <div class="bar">
      <input id="pinIn" type="password" inputmode="numeric" maxlength="4" placeholder="4-digit PIN" style="flex:1;">
      <button onclick="setPin()">Unlock</button>
    </div>
  </div>

  <div class="box">
    <h2>Live Clipboard Sync</h2>
    <textarea id="clipBox" rows="3" placeholder="Paste or type text to sync with PC clipboard..."></textarea>
    <div class="bar">
      <button onclick="pushClip()">Send to PC Clipboard</button>
      <button class="sec" onclick="copyClip()">Copy to Phone</button>
      <span id="clipMeta" class="muted"></span>
    </div>
  </div>

  <div class="box">
    <h2>Send Files to PC</h2>
    <label class="pick" for="fileIn">Tap to choose files</label>
    <input id="fileIn" type="file" multiple onchange="sendFiles(this.files)">
    <div id="upMsg" class="muted" style="margin-top:8px;"></div>
  </div>

  <div class="box">
    <div style="display:flex; justify-content:space-between; align-items:center;">
      <h2 style="margin:0;">Files from PC</h2>
      <button class="sec" onclick="poll(true)">Refresh</button>
    </div>
    <div id="files" style="margin-top:6px;"></div>
  </div>
</div>

<script>
let PIN = localStorage.getItem('droplink_pin') || '';
let lastSeq = -1;

function hdrs() { return PIN ? { 'X-DropLink-PIN': PIN } : {}; }
function setPin() { PIN = document.getElementById('pinIn').value.trim(); localStorage.setItem('droplink_pin', PIN); poll(true); }

async function poll(forceClip) {
  const res = await fetch('/api/state', { headers: hdrs() });
  if (res.status === 401) { document.getElementById('pinBox').style.display = 'block'; return; }
  document.getElementById('pinBox').style.display = 'none';
  const data = await res.json();

  if (forceClip || data.clipboard_seq !== lastSeq) {
    lastSeq = data.clipboard_seq;
    const box = document.getElementById('clipBox');
    if (document.activeElement !== box) box.value = data.clipboard_text || '';
    document.getElementById('clipMeta').textContent = data.clipboard_sender ? `Last from ${data.clipboard_sender}` : '';
  }

  const list = document.getElementById('files');
  if (!data.files.length) {
    list.innerHTML = '<div class="muted">No files shared from PC yet.</div>';
  } else {
    list.innerHTML = data.files.map(f => `
      <div class="row">
        <div><div><strong>${esc(f.name)}</strong></div><div class="muted">${esc(f.size)}</div></div>
        <a class="btn" href="/download/${encodeURIComponent(f.token)}?pin=${encodeURIComponent(PIN)}">Download</a>
      </div>
    `).join('');
  }
}

async function pushClip() {
  const text = document.getElementById('clipBox').value;
  await fetch('/api/clipboard', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...hdrs() },
    body: JSON.stringify({ text, sender: 'Phone' })
  });
  poll(true);
}

function copyClip() {
  navigator.clipboard.writeText(document.getElementById('clipBox').value).catch(() => {});
}

async function sendFiles(files) {
  if (!files || !files.length) return;
  const msg = document.getElementById('upMsg');
  msg.textContent = `Uploading ${files.length} file(s)...`;
  const form = new FormData();
  for (const f of files) form.append('file', f);
  const res = await fetch('/api/upload', { method: 'POST', headers: hdrs(), body: form });
  if (res.ok) {
    const data = await res.json();
    msg.textContent = `Sent ${data.saved.length} file(s) to PC.`;
    document.getElementById('fileIn').value = '';
  } else {
    msg.textContent = 'Upload failed (check PIN).';
  }
}

function esc(s) { return String(s).replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }
poll(true);
setInterval(() => poll(false), 2000);
</script>
</body>
</html>
"""


def make_handler(state: DropState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _auth_ok(self, qpin: str = "") -> bool:
            if not state.pin_enabled:
                return True
            return self.headers.get("X-DropLink-PIN", "") == state.pin_code or qpin == state.pin_code

        def _json(self, obj: dict, code: int = 200) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qpin = parse_qs(parsed.query).get("pin", [""])[0]
            if parsed.path == "/":
                raw = MOBILE_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/state":
                if not self._auth_ok(qpin):
                    self._json({"error": "PIN required"}, 401)
                    return
                with state.lock:
                    files = [{"token": t, "name": p.name, "size": fmt_size(p.stat().st_size)} for t, p in state.shared_files.items() if p.exists()]
                    payload = {
                        "files": files,
                        "clipboard_text": state.clipboard_text,
                        "clipboard_seq": state.clipboard_seq,
                        "clipboard_sender": state.clipboard_sender,
                    }
                self._json(payload)
                return

            if parsed.path.startswith("/download/"):
                if not self._auth_ok(qpin):
                    self.send_error(HTTPStatus.UNAUTHORIZED)
                    return
                tok = unquote(parsed.path[len("/download/"):])
                with state.lock:
                    p = state.shared_files.get(tok)
                if not p or not p.exists():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(p.name)}")
                self.send_header("Content-Length", str(p.stat().st_size))
                self.end_headers()
                with p.open("rb") as fh:
                    while chunk := fh.read(65536):
                        self.wfile.write(chunk)
                state.log(f"Downloaded by device: {p.name}")
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if not self._auth_ok():
                self._json({"error": "PIN required"}, 401)
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)

            if parsed.path == "/api/clipboard":
                data = json.loads(body.decode("utf-8"))
                state.set_clipboard(data.get("text", ""), sender=data.get("sender", "Phone"))
                self._json({"ok": True})
                return

            if parsed.path == "/api/upload":
                uploaded = parse_multipart_files(self.headers.get("Content-Type", ""), body)
                saved = []
                state.receive_dir.mkdir(parents=True, exist_ok=True)
                for fn, raw in uploaded:
                    dest = state.receive_dir / fn
                    i = 1
                    while dest.exists():
                        dest = state.receive_dir / f"{dest.stem} ({i}){dest.suffix}"
                        i += 1
                    dest.write_bytes(raw)
                    saved.append(dest.name)
                    state.log(f"Received: {dest.name} ({fmt_size(len(raw))})")
                self._json({"ok": True, "saved": saved})
                return

            self.send_error(HTTPStatus.NOT_FOUND)

    return Handler


class DropLinkApp:
    BG = "#f3f3f3"

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}")
        self.root.geometry("820x560")
        self.root.minsize(720, 480)
        self.root.configure(bg=self.BG)

        self.state = DropState(Path.home() / "Downloads" / "DropLink")
        self.state.on_log = lambda m: self.root.after(0, lambda msg=m: self._append_log(msg))
        self.state.on_remote_clipboard = lambda t: self.root.after(0, lambda txt=t: self._apply_remote_clip(txt))

        self.server: ThreadingHTTPServer | None = None
        self.ip = get_lan_ip()
        self.port = DEFAULT_PORT
        self.url = f"http://{self.ip}:{self.port}"
        self.tokens: list[str] = []
        self.last_local_clip = ""

        self._build_ui()
        self._start_server()
        self._poll_local_clipboard()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except tk.TclError:
            style.theme_use("clam")

        body = ttk.Frame(self.root, padding=12)
        body.pack(fill="both", expand=True)

        # Left column: QR & Settings
        left = ttk.LabelFrame(body, text="Connect Device (Same Wi-Fi)", padding=10)
        left.pack(side="left", fill="y", padx=(0, 12))

        self.qr_canvas = tk.Canvas(left, width=200, height=200, bg="#ffffff", highlightthickness=1, highlightbackground="#d1d5db")
        self.qr_canvas.pack(pady=(0, 8))

        self.url_var = tk.StringVar(value=self.url)
        ttk.Entry(left, textvariable=self.url_var, state="readonly", justify="center", width=26).pack(fill="x", pady=(0, 6))
        ttk.Button(left, text="Copy Address", command=self._copy_url).pack(fill="x", pady=(0, 10))

        self.sync_clip_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(left, text="Auto-sync PC Clipboard", variable=self.sync_clip_var).pack(anchor="w", pady=2)

        self.pin_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(left, text=f"Require PIN ({self.state.pin_code})", variable=self.pin_var, command=self._toggle_pin).pack(anchor="w", pady=(2, 10))

        ttk.Label(left, text="Received files folder:").pack(anchor="w")
        self.rx_var = tk.StringVar(value=str(self.state.receive_dir))
        ttk.Entry(left, textvariable=self.rx_var, state="readonly", width=26).pack(fill="x", pady=(2, 6))
        btn_row = ttk.Frame(left)
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="Change...", command=self._choose_rx).pack(side="left", fill="x", expand=True)
        ttk.Button(btn_row, text="Open", command=self._open_rx).pack(side="left", padx=(6, 0))

        # Right column: Shared Files + Activity Log
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)

        files_box = ttk.LabelFrame(right, text="Files Shared to Connected Devices", padding=8)
        files_box.pack(fill="both", expand=True, pady=(0, 10))

        fbar = ttk.Frame(files_box)
        fbar.pack(fill="x", pady=(0, 6))
        ttk.Button(fbar, text="Add Files...", command=self._add_files).pack(side="left")
        ttk.Button(fbar, text="Remove Selected", command=self._remove_file).pack(side="left", padx=6)

        self.file_lb = tk.Listbox(files_box, bg="#ffffff", fg="#111827", relief="solid", borderwidth=1, font=("Segoe UI", 9))
        self.file_lb.pack(fill="both", expand=True)

        log_box = ttk.LabelFrame(right, text="Activity", padding=8)
        log_box.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_box, height=7, bg="#ffffff", fg="#374151", relief="solid", borderwidth=1, font=("Consolas", 9), state="disabled")
        self.log_text.pack(fill="both", expand=True)

    def _draw_qr(self, text: str) -> None:
        self.qr_canvas.delete("all")
        mat = make_qr_matrix(text)
        scale = 200 / len(mat)
        for r, row in enumerate(mat):
            for c, val in enumerate(row):
                if val:
                    self.qr_canvas.create_rectangle(c * scale, r * scale, (c + 1) * scale, (r + 1) * scale, fill="#111827", outline="")

    def _start_server(self) -> None:
        handler = make_handler(self.state)
        for port in range(DEFAULT_PORT, DEFAULT_PORT + 20):
            try:
                self.server = ThreadingHTTPServer(("0.0.0.0", port), handler)
                self.port = port
                break
            except OSError:
                continue
        if not self.server:
            messagebox.showerror(APP_NAME, "Could not start local server.")
            return
        self.url = f"http://{self.ip}:{self.port}"
        self.url_var.set(self.url)
        self._draw_qr(self.url)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._append_log(f"Listening on {self.url}")

    def _poll_local_clipboard(self) -> None:
        if self.sync_clip_var.get():
            try:
                txt = self.root.clipboard_get()
                if isinstance(txt, str) and txt != self.last_local_clip and len(txt) < 50000:
                    self.last_local_clip = txt
                    self.state.set_clipboard(txt, sender="PC")
            except tk.TclError:
                pass
        self.root.after(2000, self._poll_local_clipboard)

    def _apply_remote_clip(self, text: str) -> None:
        if not self.sync_clip_var.get():
            return
        self.last_local_clip = text
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _toggle_pin(self) -> None:
        self.state.pin_enabled = self.pin_var.get()
        self._append_log(f"PIN {'enabled' if self.state.pin_enabled else 'disabled'}.")

    def _copy_url(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.url)
        self._append_log("Address copied to clipboard.")

    def _choose_rx(self) -> None:
        chosen = filedialog.askdirectory(initialdir=str(self.state.receive_dir))
        if chosen:
            self.state.receive_dir = Path(chosen)
            self.rx_var.set(chosen)

    def _open_rx(self) -> None:
        self.state.receive_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(self.state.receive_dir))
        else:
            subprocess.Popen(["xdg-open", str(self.state.receive_dir)])

    def _add_files(self) -> None:
        for p_str in filedialog.askopenfilenames(title="Select files to share"):
            p = Path(p_str)
            self.tokens.append(self.state.add_file(p))
            self.file_lb.insert("end", f"{p.name} ({fmt_size(p.stat().st_size)})")

    def _remove_file(self) -> None:
        sel = self.file_lb.curselection()
        if not sel:
            return
        idx = sel[0]
        self.state.remove_file(self.tokens.pop(idx))
        self.file_lb.delete(idx)

    def _append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{ts}] {msg}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.server:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    DropLinkApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
