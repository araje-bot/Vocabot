#!/usr/bin/env python3
"""
Ollama -> 1.28" round GC9A01 display (240x240).

  Phone/laptop  ->  http://<pi-ip>:5000   type a prompt
  Pi's panel    ->  shows ONLY the model's response, auto-scrolling

Wiring (BCM):
  VCC->3V3(pin1)  GND->GND(pin6)  SCL->GPIO11(pin23)  SDA->GPIO10(pin19)
  DC ->GPIO25(pin22)  CS->GPIO8(pin24)  RST->GPIO27(pin13)
"""

import json
import textwrap
import threading
import time

import board
import displayio
import requests
import terminalio
from adafruit_display_text import bitmap_label
from flask import Flask, render_template_string, request

# ---------------------------------------------------------------- config

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "llama3.2:1b"
PORT = 5000

OPTIONS = {"num_ctx": 1024, "num_predict": 200, "num_thread": 4}

FONT_SCALE = 2      # 1 = smallest (~14px tall). 2 = readable on a 1.28" panel.
LINE_GAP = 2        # extra px between lines, before scaling
SAFE_BOX = 168      # inscribed square inside the 240px circle (240/sqrt2 - margin)
TEXT_COLOR = 0xFFFFFF
IDLE_COLOR = 0x333333
REDRAW_INTERVAL = 0.12   # seconds; caps redraws so SPI doesn't thrash

# ---------------------------------------------------------------- display

displayio.release_displays()

try:
    from fourwire import FourWire            # CircuitPython 9+ / recent Blinka
except ImportError:
    from displayio import FourWire           # older Blinka

from adafruit_gc9a01a import GC9A01A

_bus = FourWire(
    board.SPI(),
    command=board.D25,
    chip_select=board.D8,
    reset=board.D27,
    baudrate=32_000_000,
)
display = GC9A01A(_bus, width=240, height=240, auto_refresh=False)

_fw, _fh = terminalio.FONT.get_bounding_box()[:2]
CHAR_W = _fw * FONT_SCALE
LINE_H = (_fh + LINE_GAP) * FONT_SCALE
COLS = max(8, SAFE_BOX // CHAR_W)
ROWS = max(3, SAFE_BOX // LINE_H)

_group = displayio.Group()
_labels = []
_top = (240 - ROWS * LINE_H) // 2 + LINE_H // 2

for i in range(ROWS):
    lbl = bitmap_label.Label(
        terminalio.FONT,
        text="",
        color=TEXT_COLOR,
        scale=FONT_SCALE,
        anchor_point=(0.5, 0.5),
    )
    lbl.anchored_position = (120, _top + i * LINE_H)
    _group.append(lbl)
    _labels.append(lbl)

try:
    display.root_group = _group      # newer API
except AttributeError:
    display.show(_group)             # older API


def _paint(lines, color=TEXT_COLOR):
    """Write up to ROWS lines onto the panel in one refresh."""
    window = lines[-ROWS:]
    pad = [""] * (ROWS - len(window))
    for lbl, text in zip(_labels, pad + window):
        lbl.color = color
        if lbl.text != text:
            lbl.text = text
    display.refresh()


# ---------------------------------------------------------------- state

_buffer = ""
_lines = []
_dirty = threading.Event()
_state_lock = threading.Lock()


def _rewrap():
    global _lines
    out = []
    for para in _buffer.split("\n"):
        if not para.strip():
            out.append("")
            continue
        out.extend(textwrap.wrap(para, width=COLS) or [""])
    _lines = out


def _render_loop():
    """Single thread owns the panel. Repaints at most every REDRAW_INTERVAL."""
    while True:
        _dirty.wait()
        _dirty.clear()
        with _state_lock:
            snapshot = list(_lines)
            idle = not _buffer
        try:
            _paint(["ready"] if idle else snapshot, IDLE_COLOR if idle else TEXT_COLOR)
        except Exception as exc:          # never let a draw error kill the thread
            print("render error:", exc)
        time.sleep(REDRAW_INTERVAL)


# ---------------------------------------------------------------- ollama

def generate(prompt):
    global _buffer
    with _state_lock:
        _buffer = ""
        _rewrap()
    _dirty.set()

    payload = {"model": MODEL, "prompt": prompt, "stream": True, "options": OPTIONS}
    try:
        with requests.post(OLLAMA_URL, json=payload, stream=True, timeout=600) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                piece = chunk.get("response")
                if piece:
                    with _state_lock:
                        _buffer += piece
                        _rewrap()
                    _dirty.set()
                if chunk.get("done"):
                    break
    except Exception as exc:
        with _state_lock:
            _buffer += f"\n[error: {exc}]"
            _rewrap()
        _dirty.set()


# ---------------------------------------------------------------- web

app = Flask(__name__)

PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ask</title>
<style>
 :root{color-scheme:dark}
 body{margin:0;padding:24px;background:#111;color:#eee;
      font:16px/1.5 system-ui,-apple-system,sans-serif}
 h1{font-size:18px;font-weight:600;margin:0 0 16px;color:#888}
 textarea{width:100%;box-sizing:border-box;min-height:140px;padding:14px;font:inherit;
          background:#1c1c1c;color:#eee;border:1px solid #333;border-radius:10px}
 textarea:focus{outline:none;border-color:#666}
 button{margin-top:14px;width:100%;padding:16px;font:inherit;font-weight:600;
        background:#2d6cdf;color:#fff;border:0;border-radius:10px}
 button:disabled{background:#333;color:#777}
 #s{margin-top:14px;min-height:20px;color:#888;font-size:14px}
</style></head><body>
 <h1>Send to display</h1>
 <textarea id="p" placeholder="Ask something short..." autofocus></textarea>
 <button id="go">Send</button>
 <div id="s"></div>
<script>
 const p=document.getElementById('p'),go=document.getElementById('go'),s=document.getElementById('s');
 async function send(){
   const t=p.value.trim(); if(!t) return;
   go.disabled=true; s.textContent='Generating...';
   try{ await fetch('/ask',{method:'POST',body:new URLSearchParams({prompt:t})});
        s.textContent='Sent. Watch the display.'; p.value=''; }
   catch(e){ s.textContent='Failed: '+e; }
   go.disabled=false; p.focus();
 }
 go.onclick=send;
 p.addEventListener('keydown',e=>{ if((e.metaKey||e.ctrlKey)&&e.key==='Enter') send(); });
</script></body></html>
"""


@app.route("/")
def index():
    return render_template_string(PAGE)


@app.route("/ask", methods=["POST"])
def ask():
    prompt = (request.form.get("prompt") or "").strip()
    if prompt:
        threading.Thread(target=generate, args=(prompt,), daemon=True).start()
    return "", 204


if __name__ == "__main__":
    print(f"panel geometry: {COLS} cols x {ROWS} rows "
          f"(char {CHAR_W}x{LINE_H}px, scale {FONT_SCALE})")
    threading.Thread(target=_render_loop, daemon=True).start()
    _dirty.set()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
