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
import os
import threading
import time

import board
import displayio
import numpy as np
import requests
from flask import Flask, jsonify, render_template_string, request
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- config

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "gemma3:270m"   # Google; faster AND more coherent than qwen2.5:0.5b in testing
PORT = 5000

OPTIONS = {"num_ctx": 1024, "num_predict": 200, "num_thread": 4}

FONT_PATH = os.path.expanduser("~/fonts/Inter-Variable.ttf")
FONT_PX = 17        # exact pixel size, not a multiple-of-bitmap-font scale
LINE_GAP = 4        # extra px between lines
SAFE_BOX = 168      # inscribed square inside the 240px circle (240/sqrt2 - margin)
MAX_ROWS = 7        # hard cap: never show more than this many lines
TEXT_COLOR = (242, 242, 242)
IDLE_COLOR = (51, 51, 51)
THINKING_COLOR = (150, 150, 150)   # distinct from idle/streaming: system is busy
ERROR_COLOR = (255, 120, 120)      # errors must be recognizable at a glance
BG_COLOR = (0, 0, 0)
REDRAW_INTERVAL = 0.05   # seconds; direct-SPI writes take ~35ms, so this stays responsive
THINKING_INTERVAL = 0.4   # seconds per dot in the "thinking..." pulse
SCROLL_STEPS = 5           # frames used to slide the text up by one line
SCROLL_FRAME_DT = 0.02     # seconds between scroll-animation frames (~100ms total)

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
display = GC9A01A(_bus, width=240, height=240, auto_refresh=False)   # runs init sequence only
_RAMWR = 0x2C   # MIPI DCS "Write Memory": init already set CASET/RASET to the full 0-239 range

_font = ImageFont.truetype(FONT_PATH, FONT_PX)
try:
    _font.set_variation_by_name("Regular")   # Inter ships as a variable font
except Exception:
    pass

_ascent, _descent = _font.getmetrics()
LINE_H = _ascent + _descent + LINE_GAP
ROWS = min(MAX_ROWS, max(3, SAFE_BOX // LINE_H))
_top = (240 - ROWS * LINE_H) // 2

_img = Image.new("RGB", (240, 240), BG_COLOR)
_draw = ImageDraw.Draw(_img)


def _text_width(text):
    return _draw.textlength(text, font=_font)


def _wrap_pixels(text, max_width):
    """Word-wrap text to fit max_width pixels using the actual proportional font."""
    words = text.split(" ")
    lines = []
    cur = ""
    for word in words:
        trial = word if not cur else f"{cur} {word}"
        if _text_width(trial) <= max_width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
            cur = ""
        if _text_width(word) <= max_width:
            cur = word
            continue
        # single word wider than the box: hard-break by character
        piece = ""
        for ch in word:
            if _text_width(piece + ch) <= max_width:
                piece += ch
            else:
                lines.append(piece)
                piece = ch
        cur = piece
    if cur or not lines:
        lines.append(cur)
    return lines


def _render_frame(display_lines, color, y_offset=0):
    """Draw exactly the given lines and push the frame straight over SPI.

    This bypasses displayio's Group/TileGrid/Bitmap compositing, which is a
    pure-Python pixel loop on Blinka (no compiled C core like real
    CircuitPython boards have) and measured ~1.2s per full-screen refresh.
    Writing the RAMWR command + raw RGB565 bytes directly through the same
    FourWire bus takes ~30-50ms instead: CASET/RASET were already set to the
    full 0-239 range during init, so a plain memory write covers the screen.
    """
    _draw.rectangle([0, 0, 240, 240], fill=BG_COLOR)
    y = _top + y_offset
    for text in display_lines:
        if text:
            w = _text_width(text)
            x = (240 - w) / 2
            _draw.text((x, y), text, font=_font, fill=color)
        y += LINE_H

    rgb = np.asarray(_img, dtype=np.uint16)
    rgb565 = (
        ((rgb[:, :, 0] & 0xF8) << 8)
        | ((rgb[:, :, 1] & 0xFC) << 3)
        | (rgb[:, :, 2] >> 3)
    ).astype(">u2")   # MIPI DCS RAMWR expects big-endian RGB565 on the wire
    _bus.send(_RAMWR, rgb565.tobytes())


def _paint(lines, color=TEXT_COLOR):
    """Render up to ROWS lines onto the panel in one refresh, anchored top-left."""
    window = lines[-ROWS:]
    pad = [""] * (ROWS - len(window))
    _render_frame(window + pad, color)


def _scroll_paint(combined_lines, color):
    """Slide the block up by one line height instead of an abrupt cut, so text
    reads as continuous motion rather than jumping when it overflows."""
    step = LINE_H / SCROLL_STEPS
    for i in range(1, SCROLL_STEPS + 1):
        _render_frame(combined_lines, color, y_offset=-round(step * i))
        time.sleep(SCROLL_FRAME_DT)


# ---------------------------------------------------------------- state

_buffer = ""
_lines = []
_generating = False
_error = False
_dirty = threading.Event()
_state_lock = threading.Lock()

CURSOR_CHAR = "_"
BLINK_INTERVAL = 0.5   # seconds; on/off half-period, matches the browser version


def _rewrap():
    global _lines
    out = []
    for para in _buffer.split("\n"):
        if not para.strip():
            out.append("")
            continue
        out.extend(_wrap_pixels(para, SAFE_BOX))
    _lines = out


def _with_cursor(lines):
    lines = list(lines) if lines else [""]
    if _text_width(lines[-1] + CURSOR_CHAR) <= SAFE_BOX:
        lines[-1] = lines[-1] + CURSOR_CHAR
    else:
        lines.append(CURSOR_CHAR)
    return lines


def _render_loop():
    """Single thread owns the panel. Repaints on new tokens, pulses a
    "thinking..." indicator while waiting for the first token, blinks a
    cursor while streaming, and smoothly scrolls (instead of jump-cutting)
    whenever the text overflows the visible rows."""
    cursor_on = True
    last_window = []   # last-rendered raw content window (no cursor), for scroll detection
    while True:
        fired = _dirty.wait(timeout=BLINK_INTERVAL)
        if fired:
            _dirty.clear()
        with _state_lock:
            snapshot = list(_lines)
            has_content = bool(_buffer)
            generating = _generating
            error = _error

        if generating:
            cursor_on = True if fired else not cursor_on
        else:
            cursor_on = False

        if not has_content:
            # Nothing to show yet: either fully idle, or waiting on the first
            # token. Distinguishing the two (visibility of system status) beats
            # a static "ready" sitting there while a request is in flight.
            last_window = []
            if generating:
                dots = 1 + int(time.monotonic() / THINKING_INTERVAL) % 3
                lines, color = [f"thinking{'.' * dots}"], THINKING_COLOR
            else:
                lines, color = ["ready"], IDLE_COLOR
            try:
                _paint(lines, color)
            except Exception as exc:      # never let a draw error kill the thread
                print("render error:", exc)
            time.sleep(REDRAW_INTERVAL)
            continue

        content_window = snapshot[-ROWS:]
        color = ERROR_COLOR if error else TEXT_COLOR
        display_lines = _with_cursor(list(content_window)) if (generating and cursor_on) else content_window

        try:
            is_one_line_scroll = (
                len(last_window) == ROWS
                and len(content_window) == ROWS
                and last_window != content_window
                and last_window[1:] == content_window[:-1]
            )
            if is_one_line_scroll:
                combined = last_window + [content_window[-1]]
                if generating and cursor_on:
                    combined = _with_cursor(combined)
                _scroll_paint(combined, color)
            else:
                _paint(display_lines, color)
        except Exception as exc:          # never let a draw error kill the thread
            print("render error:", exc)

        last_window = content_window
        time.sleep(REDRAW_INTERVAL)


# ---------------------------------------------------------------- ollama

def generate(prompt):
    global _buffer, _generating, _error
    with _state_lock:
        _buffer = ""
        _generating = True
        _error = False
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
            _error = True
            _rewrap()
        _dirty.set()
    finally:
        with _state_lock:
            _generating = False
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


@app.route("/display_state")
def display_state():
    """Polled by the ESP32 display over Wi-Fi: current text + state to render."""
    with _state_lock:
        buffer = _buffer
        generating = _generating
        error = _error
    if not buffer:
        if generating:
            dots = 1 + int(time.monotonic() / THINKING_INTERVAL) % 3
            return jsonify(text=f"thinking{'.' * dots}", state="thinking")
        return jsonify(text="ready", state="idle")
    state = "error" if error else ("streaming" if generating else "done")
    return jsonify(text=buffer, state=state)


@app.route("/touch_next", methods=["POST"])
def touch_next():
    """Placeholder for the vocabulary flow's "next" action (touch on the ESP32)."""
    return "", 204


if __name__ == "__main__":
    print(f"panel geometry: {ROWS} rows, {FONT_PX}px Inter, line height {LINE_H}px")
    threading.Thread(target=_render_loop, daemon=True).start()
    _dirty.set()
    app.run(host="0.0.0.0", port=PORT, threaded=True)
