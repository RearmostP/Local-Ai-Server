"""מנהל ראשי: מעביר חבילות בין תהליכים, לא נוגע בתוכן.

- לכל תהליך זהות רשומה ב-registry.json.
- לכל בקשה זהות בקשה. חבילה בלי זהות שולח/בקשה/יעד, או משולח
  לא רשום, נדחית ונרשמת ל-logs/rejected.log.
- בנוסף מתאם לאפליקציה הקיימת (OpenAI + jobs + images) שמתרגם
  בקשות אפליקציה לחבילות עם זהות "app". האפליקציה לא צריכה בנייה חדשה.
"""
import json, os, sys, threading, time, urllib.parse, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, "/srv/ai/lib")
from packet import send_packet  # noqa

HERE = os.path.dirname(os.path.abspath(__file__))
REG = json.load(open(os.path.join(HERE, "registry.json"), encoding="utf-8"))
PROCESSES = REG["processes"]
PORT = REG.get("port", 11436)
OUTPUT = "/srv/ai/data/image/output"
JOBS_FILE = os.path.join(HERE, "data", "jobs.json")
os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
_lock = threading.Lock()
_jobs = {}
try:
    _jobs = json.load(open(JOBS_FILE, encoding="utf-8"))
    for j in _jobs.values():
        if j.get("status") in ("queued", "running"):
            j["status"] = "error"; j["error"] = "manager restarted"
except Exception:
    pass

def log_reject(packet, reason):
    line = json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "reason": reason, "packet": packet},
                      ensure_ascii=False)
    with open(os.path.join(HERE, "logs", "rejected.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")

def route(packet):
    """מחזיר (קוד, תשובה). בודק זהויות ומעביר למתווך היעד."""
    sender, rid, to = packet.get("from"), packet.get("request_id"), packet.get("to")
    if not sender or not rid or not to:
        log_reject(packet, "missing identity")
        return 400, {"ok": False, "error": "missing identity: from/request_id/to required"}
    if sender not in PROCESSES:
        log_reject(packet, f"unknown sender {sender}")
        return 403, {"ok": False, "error": f"unknown process identity: {sender}"}
    if to == "manager":
        if packet.get("type") == "ping":
            return 200, {"from": "manager", "request_id": rid, "ok": True,
                         "payload": {"process": "manager", "alive": True}}
        return 400, {"ok": False, "error": "manager only routes packets"}
    target = PROCESSES.get(to)
    if not target or not target.get("url"):
        log_reject(packet, f"unknown target {to}")
        return 404, {"ok": False, "error": f"unknown or external target: {to}"}
    req = urllib.request.Request(target["url"].rstrip("/") + "/packet",
        data=json.dumps(packet, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1200) as r:
            return 200, json.loads(r.read())
    except Exception as e:
        return 502, {"from": "manager", "request_id": rid, "ok": False,
                     "error": f"target {to} unreachable: {e}"}

def packet_call(to, type_, payload=None, sender="manager", timeout=1200):
    code, resp = route({"from": sender, "request_id": uuid.uuid4().hex,
                        "to": to, "type": type_, "payload": payload or {}})
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error", f"{to} failed"))
    return resp.get("payload", {})

def _unload_others_for_basalt():
    """נעילה הדדית: Basalt לוקח כמעט את כל ה-VRAM."""
    try:
        st = packet_call("llm", "status", timeout=15)
        for name in st.get("running", []):
            packet_call("llm", "unload", {"model": name}, timeout=120)
    except Exception:
        pass
    try:
        packet_call("image", "unload", {}, timeout=120)
    except Exception:
        pass

def _stop_basalt_if_up():
    try:
        st = packet_call("basalt", "status", timeout=10)
        if st.get("state") != "off":
            packet_call("basalt", "stop", {}, timeout=60)
    except Exception:
        pass

def save_jobs():
    with _lock:
        items = sorted(_jobs.items(), key=lambda kv: kv[1].get("created", 0))[-50:]
        json.dump(dict(items), open(JOBS_FILE, "w", encoding="utf-8"),
                  ensure_ascii=False)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,Authorization")
    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")
    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.end_headers()

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/app", "/app/"):
            try:
                body = open("/srv/ai/web/index.html", "rb").read()
                self.send_response(200); self._cors()
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers(); self.wfile.write(body)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if p == "/health":
            self._json(200, {"process": "manager", "alive": True}); return
        if p == "/processes":
            out = {}
            for name, info in PROCESSES.items():
                if not info.get("url"):
                    out[name] = {"external": True, "note": info.get("note", "")}
                    continue
                try:
                    out[name] = packet_call(name, "ping", timeout=5)
                except Exception as e:
                    out[name] = {"alive": False, "error": str(e)}
            self._json(200, out); return
        if p == "/agent/sessions":
            try:
                self._json(200, packet_call("agent", "session_list", sender="app", timeout=30))
            except Exception as e:
                self._json(502, {"ok": False, "error": str(e)})
            return
        if p == "/agent/personalities":
            try:
                self._json(200, packet_call("agent", "personality_list", sender="app", timeout=30))
            except Exception as e:
                self._json(502, {"ok": False, "error": str(e)})
            return
        if p == "/basalt/status":
            try:
                self._json(200, packet_call("basalt", "status", sender="app", timeout=15))
            except Exception as e:
                self._json(200, {"model": "basalt-qwen4", "state": "off",
                                 "loading_pct": None, "tools_up": False,
                                 "error": str(e)})
            return
        if p == "/v1/models":
            data = [{"id": "image-model", "object": "model", "owned_by": "local"},
                    {"id": "agent-local", "object": "model", "owned_by": "local"},
                    {"id": "basalt-qwen4", "object": "model", "owned_by": "basalt"}]
            try:
                st = packet_call("llm", "status", timeout=10)
                for m in st.get("models", []):
                    data.append({"id": m["name"], "object": "model",
                                 "owned_by": "library"})
            except Exception:
                pass
            self._json(200, {"object": "list", "data": data}); return
        if p.startswith("/jobs/"):
            job = _jobs.get(p.rsplit("/", 1)[1])
            if not job:
                self._json(404, {"error": "job not found"}); return
            self._json(200, self._job_view(job)); return
        if p.startswith("/images/"):
            name = os.path.basename(p.rsplit("/", 1)[1])
            fp = os.path.join(OUTPUT, name)
            if not os.path.isfile(fp):
                self._json(404, {"error": "image not found"}); return
            raw = open(fp, "rb").read()
            self.send_response(200); self._cors()
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers(); self.wfile.write(raw); return
        if p == "/images":
            names = sorted(os.listdir(OUTPUT)) if os.path.isdir(OUTPUT) else []
            self._json(200, {"images": [n for n in names if n.endswith(".png")]})
            return
        self._json(404, {"error": "not found"})

    def _job_view(self, job):
        view = dict(job)
        if job.get("status") == "done" and job.get("result", {}).get("image"):
            host = self.headers.get("Host", f"127.0.0.1:{PORT}")
            r = job["result"]
            view["result"] = dict(r)
            view["result"]["image_url"] = f"http://{host}/images/{r['image']}"
            view["filename"] = r["image"]
            view["reason_he"] = r.get("reason_he", "")
            view["model_name"] = r.get("model_name", "")
            view["seconds"] = r.get("seconds", "")
            view["text"] = (f"{r.get('reason_he','')}\n\n"
                            f"![תמונה](http://{host}/images/{r['image']})\n\n"
                            f"מודל: {r.get('model_name','')} · {r.get('seconds','')} שניות")
        elif job.get("status") == "done":
            view["text"] = job.get("result", {}).get("reply_he", "")
        return view

    def do_DELETE(self):
        p = self.path.split("?")[0]
        if p.startswith("/agent/sessions/"):
            chat_id = urllib.parse.unquote(p.rsplit("/", 1)[1])
            try:
                self._json(200, packet_call("agent", "session_delete",
                    {"chat_id": chat_id}, sender="app", timeout=30))
            except Exception as e:
                self._json(502, {"ok": False, "error": str(e)})
            return
        if p.startswith("/images/"):
            name = os.path.basename(p.rsplit("/", 1)[1])
            fp = os.path.join(OUTPUT, name)
            if name.endswith(".png") and os.path.isfile(fp):
                os.remove(fp); self._json(200, {"deleted": name}); return
            self._json(404, {"error": "image not found"}); return
        self._json(404, {"error": "not found"})

    def do_POST(self):
        p = self.path.split("?")[0]
        try:
            body = self._body()
        except Exception as e:
            self._json(400, {"ok": False, "error": str(e)}); return
        if p == "/packet":
            code, resp = route(body); self._json(code, resp); return
        try:
            if p == "/v1/chat/completions":
                self._chat(body); return
            if p == "/jobs/image":
                self._start_job(body); return
            if p == "/agent/sessions":
                self._json(200, packet_call("agent", "session_create", body, sender="app", timeout=30)); return
            if p == "/agent/personality":
                self._json(200, packet_call("agent", "personality_set", body, sender="app", timeout=30)); return
            if p == "/agent/sessions/sync":
                created = deleted = 0
                for item in body.get("sessions", []):
                    packet_call("agent", "session_create", item, sender="app", timeout=30)
                    created += 1
                for chat_id in body.get("pending_deletes", []):
                    packet_call("agent", "session_delete", {"chat_id": chat_id}, sender="app", timeout=30)
                    deleted += 1
                self._json(200, {"ok": True, "synced": created, "deleted": deleted}); return
            if p == "/basalt/start":
                _unload_others_for_basalt()
                self._json(200, packet_call("basalt", "start", {}, sender="app", timeout=60)); return
            if p == "/basalt/stop":
                self._json(200, packet_call("basalt", "stop", {}, sender="app", timeout=90)); return
            if p == "/extract":
                res = packet_call("tools", "extract", body, sender="app")
                self._json(200, res); return
            self._json(404, {"error": "not found"})
        except Exception as e:
            self._json(500, {"error": str(e)})

    def _chat(self, body):
        model = body.get("model", "")
        messages = body.get("messages", [])
        extra = {}
        if model == "basalt-qwen4":
            _unload_others_for_basalt()
            res = packet_call("basalt", "chat",
                {"messages": messages,
                 "tools": body.get("internet_tools", True)}, sender="app")
            content = res.get("content", "")
            extra = {"tools_used": res.get("tools_used", [])}
        elif model == "image-model":
            _stop_basalt_if_up()
            text = ""
            ref = None
            for m in reversed(messages):
                if m.get("role") != "user":
                    continue
                c = m.get("content", "")
                if isinstance(c, str):
                    text = c
                elif isinstance(c, list):
                    for part in c:
                        if part.get("type") == "text":
                            text = part.get("text", "")
                        if part.get("type") == "image_url":
                            ref = part.get("image_url", {}).get("url")
                break
            res = packet_call("image", "generate",
                {"prompt": text, "reference_image": ref,
                 "remember_previous": True}, sender="app")
            if res.get("action") == "chat":
                content = res.get("reply_he", "")
            else:
                host = self.headers.get("Host", f"127.0.0.1:{PORT}")
                content = (f"{res.get('reason_he','')}\n\n"
                           f"![תמונה](http://{host}/images/{res['image']})")
        else:
            # צ'אט עם מזהה (אפליקציה) או מודל agent-local (ננובוט)
            # עובר דרך סביבת האג'נט: session, זיכרון, כלים.
            _stop_basalt_if_up()
            session_id = (body.get("chat_id") or body.get("session_id")
                          or body.get("user") or "")
            if model == "agent-local" or session_id:
                try:
                    res = packet_call("agent", "chat",
                        {"chat_id": session_id or "nanobot-main",
                         "title": body.get("title", ""),
                         "source": body.get("source", "app"),
                         "personality": body.get("personality", ""),
                         "model": model, "messages": messages}, sender="app")
                    content = res.get("content", "")
                    extra = {"session_id": res.get("session_id"),
                             "personality": res.get("personality", ""),
                             "memory_hits": res.get("memory_hits", 0),
                             "tools_used": res.get("tools_used", [])}
                except Exception as e:
                    if "unreachable" not in str(e):
                        raise
                    # אג'נט למטה: צ'אט רגיל ממשיך לעבוד, בלי session.
                    res = packet_call("llm", "chat",
                        {"model": model if model != "agent-local" else "qwen4-local:32k",
                         "messages": messages}, sender="app")
                    content = res.get("content", "")
                    extra = {"agent_fallback": True}
            else:
                res = packet_call("llm", "chat",
                    {"model": model, "messages": messages}, sender="app")
                content = res.get("content", "")
        if body.get("stream"):
            self.send_response(200); self._cors()
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = {"id": "chatcmpl-local", "object": "chat.completion.chunk",
                     "model": model,
                     "choices": [{"index": 0, "delta": {"content": content},
                                  "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
            done = {"id": "chatcmpl-local", "object": "chat.completion.chunk",
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            self.wfile.write(f"data: {json.dumps(done)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            resp = {"id": "chatcmpl-local",
                "object": "chat.completion", "model": model,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": content}}]}
            resp.update(extra if model != "image-model" else {})
            self._json(200, resp)

    def _start_job(self, body):
        job_id = uuid.uuid4().hex[:12]
        job = {"id": job_id, "status": "queued", "created": time.time()}
        _jobs[job_id] = job; save_jobs()
        def run():
            job["status"] = "running"; save_jobs()
            try:
                payload = {"prompt": body.get("prompt", ""),
                           "negative_prompt": body.get("negative_prompt"),
                           "reference_image": body.get("reference_image"),
                           "denoise": body.get("denoise", 0.65),
                           "force_model": body.get("force_model"),
                           "remember_previous": body.get("remember_previous", True)}
                job["result"] = packet_call("image", "generate", payload, sender="app")
                job["status"] = "done"
            except Exception as e:
                job["status"] = "error"; job["error"] = str(e)
            save_jobs()
        threading.Thread(target=run, daemon=True).start()
        self._json(202, {"job_id": job_id, "status": "queued"})

if __name__ == "__main__":
    print(f"manager on 0.0.0.0:{PORT}, processes: {list(PROCESSES)}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
