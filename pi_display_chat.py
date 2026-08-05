#!/usr/bin/env python3
"""
Pi display chat.

  /          -> input page. Open this on your phone or laptop.
  /display   -> output page. Open this fullscreen on the Pi's monitor.

Only the model's response is rendered on /display. The prompt is never shown.
"""

import json
import queue
import threading

import requests
from flask import Flask, Response, render_template_string, request

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "llama3.2:1b"
PORT = 5000

OPTIONS = {
    "num_ctx": 1024,
    "num_predict": 200,
    "num_thread": 4,
}

app = Flask(__name__)
_subscribers = []
_lock = threading.Lock()


def broadcast(event, data=""):
    with _lock:
        for q in list(_subscribers):
            q.put((event, data))


def generate(prompt):
    broadcast("clear")
    payload = {"model": MODEL, "prompt": prompt, "stream": True, "options": OPTIONS}
    try:
        with requests.post(OLLAMA_URL, json=payload, stream=True, timeout=600) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("response"):
                    broadcast("token", chunk["response"])
                if chunk.get("done"):
                    break
    except Exception as exc:
        broadcast("token", f"\n\n[error: {exc}]")
    finally:
        broadcast("done")


INPUT_PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ask</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; padding:24px; background:#111; color:#eee;
         font:16px/1.5 system-ui,-apple-system,sans-serif; }
  h1 { font-size:18px; font-weight:600; margin:0 0 16px; color:#888; }
  textarea { width:100%; box-sizing:border-box; min-height:140px; padding:14px;
             font:inherit; background:#1c1c1c; color:#eee;
             border:1px solid #333; border-radius:10px; resize:vertical; }
  textarea:focus { outline:none; border-color:#666; }
  button { margin-top:14px; width:100%; padding:16px; font:inherit; font-weight:600;
           background:#2d6cdf; color:#fff; border:0; border-radius:10px; }
  button:active { background:#1f52ad; }
  button:disabled { background:#333; color:#777; }
  #status { margin-top:14px; min-height:20px; color:#888; font-size:14px; }
</style>
</head><body>
  <h1>Send to display</h1>
  <textarea id="p" placeholder="Type your question..." autofocus></textarea>
  <button id="go">Send</button>
  <div id="status"></div>
<script>
  const p = document.getElementById('p');
  const go = document.getElementById('go');
  const status = document.getElementById('status');

  async function send() {
    const text = p.value.trim();
    if (!text) return;
    go.disabled = true;
    status.textContent = 'Generating...';
    const body = new URLSearchParams({ prompt: text });
    try {
      await fetch('/ask', { method: 'POST', body });
      status.textContent = 'Sent. Watch the display.';
      p.value = '';
    } catch (e) {
      status.textContent = 'Failed: ' + e;
    }
    go.disabled = false;
    p.focus();
  }

  go.addEventListener('click', send);
  p.addEventListener('keydown', e => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') send();
  });
</script>
</body></html>
"""

DISPLAY_PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8">
<title>Display</title>
<style>
  html,body { height:100%; margin:0; background:#000; }
  body { display:flex; align-items:center; justify-content:center; padding:5vh 6vw;
         box-sizing:border-box; overflow:hidden; }
  #out { color:#f2f2f2; font:400 clamp(28px, 4.2vw, 68px)/1.4
         system-ui,-apple-system,"Segoe UI",sans-serif;
         white-space:pre-wrap; word-break:break-word; max-width:100%;
         max-height:90vh; overflow-y:auto; scrollbar-width:none; }
  #out::-webkit-scrollbar { display:none; }
  .idle { color:#333 !important; }
  #cursor { display:inline-block; width:0.5em; height:1em; background:#f2f2f2;
            vertical-align:text-bottom; animation:blink 1s steps(2) infinite; }
  #cursor.hidden { display:none; }
  @keyframes blink { 0%,50% {opacity:1} 50.01%,100% {opacity:0} }
</style>
</head><body>
  <div id="out" class="idle">ready</div>
<script>
  const out = document.getElementById('out');
  let buf = '';
  let cursor = null;

  function render(showCursor) {
    out.textContent = buf;
    if (showCursor) {
      cursor = document.createElement('span');
      cursor.id = 'cursor';
      out.appendChild(cursor);
    }
    out.scrollTop = out.scrollHeight;
  }

  function connect() {
    const es = new EventSource('/stream');

    es.addEventListener('clear', () => {
      buf = '';
      out.classList.remove('idle');
      render(true);
    });

    es.addEventListener('token', e => {
      buf += JSON.parse(e.data);
      render(true);
    });

    es.addEventListener('done', () => render(false));

    es.onerror = () => { es.close(); setTimeout(connect, 2000); };
  }

  connect();
</script>
</body></html>
"""


@app.route("/")
def index():
    return render_template_string(INPUT_PAGE)


@app.route("/display")
def display():
    return render_template_string(DISPLAY_PAGE)


@app.route("/ask", methods=["POST"])
def ask():
    prompt = (request.form.get("prompt") or "").strip()
    if prompt:
        threading.Thread(target=generate, args=(prompt,), daemon=True).start()
    return "", 204


@app.route("/stream")
def stream():
    q = queue.Queue()
    with _lock:
        _subscribers.append(q)

    def events():
        try:
            yield ": connected\n\n"
            while True:
                event, data = q.get()
                yield f"event: {event}\ndata: {json.dumps(data)}\n\n"
        finally:
            with _lock:
                if q in _subscribers:
                    _subscribers.remove(q)

    return Response(
        events(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
