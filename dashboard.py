from datetime import datetime
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import socket
import threading
from urllib.parse import quote, unquote, urlsplit


MAX_REPORTS = 32
MAX_KEY_LENGTH = 64
MAX_VALUE_LENGTH = 256
MAX_REQUEST_SIZE = 4096


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def local_ip_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 80))
        address = probe.getsockname()[0]
        if not address.startswith("127."):
            return address
    except OSError:
        pass
    finally:
        probe.close()

    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if not address.startswith("127."):
                return address
    except OSError as error:
        logging.warning("Could not determine dashboard LAN address: %s", error)
    return "IP unavailable"


class Dashboard:
    def __init__(self, logs):
        self.logs = logs
        self.state_path = logs / "dashboard-state.json"
        self.lock = threading.Lock()
        self.tasks = {}
        self.records = {}
        self.pending = set()
        self._load()

    def _load(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("state must be a JSON object")
            for name, record in data.items():
                if not isinstance(name, str) or not isinstance(record, dict):
                    continue
                reports = record.get("reports", {})
                if not isinstance(reports, dict):
                    reports = {}
                result = record.get("result")
                if result not in (
                    "NEVER",
                    "OK",
                    "FAILED",
                    "TIMEOUT",
                    "START ERROR",
                    "INTERRUPTED",
                    "STOPPED",
                ):
                    result = "NEVER"
                duration = record.get("duration")
                if not isinstance(duration, (int, float)) or isinstance(duration, bool):
                    duration = None
                self.records[name] = {
                    "started_at": record.get("started_at")
                    if isinstance(record.get("started_at"), str)
                    else None,
                    "finished_at": record.get("finished_at")
                    if isinstance(record.get("finished_at"), str)
                    else None,
                    "duration": duration,
                    "result": "INTERRUPTED" if record.get("running") else result,
                    "running": False,
                    "enabled": record.get("enabled") is not False,
                    "reports": {
                        key: value
                        for key, value in list(reports.items())[:MAX_REPORTS]
                        if isinstance(key, str)
                        and isinstance(value, str)
                        and len(key) <= MAX_KEY_LENGTH
                        and len(value) <= MAX_VALUE_LENGTH
                    },
                }
        except FileNotFoundError:
            return
        except (OSError, ValueError, json.JSONDecodeError) as error:
            logging.error("Could not load dashboard state: %s", error)

    def _save(self):
        temporary = self.state_path.with_suffix(".tmp")
        try:
            temporary.write_text(
                json.dumps(self.records, separators=(",", ":"), ensure_ascii=True),
                encoding="utf-8",
            )
            temporary.replace(self.state_path)
        except OSError as error:
            logging.error("Could not save dashboard state: %s", error)
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def set_tasks(self, tasks):
        with self.lock:
            self.tasks = tasks
            for task_id in tasks:
                self.records.setdefault(
                    task_id,
                    {
                        "started_at": None,
                        "finished_at": None,
                        "duration": None,
                        "result": "NEVER",
                        "running": False,
                        "enabled": True,
                        "reports": {},
                    },
                )

    def start_run(self, task_id):
        with self.lock:
            record = self.records[task_id]
            record["started_at"] = timestamp()
            record["running"] = True
            self._save()

    def finish_run(self, task_id, result, duration):
        with self.lock:
            record = self.records[task_id]
            record.update(
                finished_at=timestamp(),
                duration=round(duration, 1),
                result=result,
                running=False,
            )
            self._save()

    def fail_to_start(self, task_id):
        self.finish_run(task_id, "START ERROR", 0)

    def report(self, task_id, key, value):
        with self.lock:
            if task_id not in self.tasks:
                return "unknown"
            reports = self.records[task_id]["reports"]
            if key not in reports and len(reports) >= MAX_REPORTS:
                return "full"
            reports[key] = value
            self._save()
            return "ok"

    def trigger(self, task_id):
        with self.lock:
            if task_id not in self.tasks:
                return "unknown"
            if not self.records[task_id]["enabled"]:
                return "disabled"
            if self.records[task_id]["running"]:
                return "running"
            self.pending.add(task_id)
            return "queued"

    def set_enabled(self, task_id, enabled):
        with self.lock:
            if task_id not in self.tasks:
                return "unknown"
            self.records[task_id]["enabled"] = enabled
            if not enabled:
                self.pending.discard(task_id)
            self._save()
            return "ok"

    def is_enabled(self, task_id):
        with self.lock:
            record = self.records.get(task_id)
            return record is not None and record["enabled"]

    def take_triggers(self):
        with self.lock:
            pending = self.pending
            self.pending = set()
            return pending

    def snapshot(self):
        with self.lock:
            return [
                (
                    task_id,
                    task.copy(),
                    {
                        **self.records[task_id],
                        "reports": self.records[task_id]["reports"].copy(),
                    },
                )
                for task_id, task in self.tasks.items()
            ]

    def start_server(self, port):
        dashboard = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "TaskDashboard"
            sys_version = ""

            def log_message(self, _format, *args):
                return

            def _respond(self, status, body="", content_type="text/plain; charset=utf-8"):
                encoded = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if encoded:
                    self.wfile.write(encoded)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/api/status":
                    statuses = []
                    for task_id, _task, record in dashboard.snapshot():
                        state = (
                            "DISABLED"
                            if not record["enabled"]
                            else "RUNNING"
                            if record["running"]
                            else record["result"]
                        )
                        time_value = (
                            record["started_at"]
                            if record["running"]
                            else record["finished_at"]
                        )
                        statuses.append(
                            {
                                "id": task_id,
                                "state": state,
                                "class": state_class(state),
                                "enabled": record["enabled"],
                                "time": (
                                    f"{time_value[5:10]} {time_value[11:19]}"
                                    if time_value
                                    else "-"
                                ),
                                "duration": (
                                    f'{record["duration"]:g}s'
                                    if isinstance(record["duration"], (int, float))
                                    else "-"
                                ),
                                "reports": ", ".join(
                                    f"{key}={value}"
                                    for key, value in sorted(record["reports"].items())
                                )
                                or "-",
                            }
                        )
                    self._respond(
                        200,
                        json.dumps(statuses, separators=(",", ":"), ensure_ascii=True),
                        "application/json; charset=utf-8",
                    )
                    return
                if path != "/":
                    self._respond(404, "Not found")
                    return
                rows = []
                address = local_ip_address()
                for task_id, task, record in dashboard.snapshot():
                    state = (
                        "DISABLED"
                        if not record["enabled"]
                        else "RUNNING"
                        if record["running"]
                        else record["result"]
                    )
                    time_value = record["started_at"] if record["running"] else record["finished_at"]
                    if time_value:
                        time_value = f"{time_value[5:10]} {time_value[11:19]}"
                    else:
                        time_value = "-"
                    duration = (
                        f'{record["duration"]:g}s'
                        if isinstance(record["duration"], (int, float))
                        else "-"
                    )
                    reports = ", ".join(
                        f"{html.escape(key)}={html.escape(value)}"
                        for key, value in sorted(record["reports"].items())
                    ) or "-"
                    log_path = dashboard.logs / f"{task_id}.log"
                    try:
                        with log_path.open("rb") as log_file:
                            log_file.seek(0, 2)
                            end = log_file.tell()
                            log_file.seek(max(0, end - 2048))
                            log_output = log_file.read(2048).decode("utf-8", "replace").strip()
                    except FileNotFoundError:
                        log_output = ""
                    except OSError as error:
                        logging.warning("Could not read task log %s: %s", log_path, error)
                        log_output = ""
                    output = (
                        f"<details><summary>OUTPUT</summary><pre>{html.escape(log_output)}</pre></details>"
                        if log_output
                        else ""
                    )
                    rows.append(
                        f'<tr data-task="{html.escape(task_id, quote=True)}">'
                        f"<th>{html.escape(task['name'])}<small>{html.escape(task_id)} · "
                        f'every {task["interval"]:g}s</small>{output}</th>'
                        f"<td><b class=\"state {state_class(state)}\">{html.escape(state)}</b></td>"
                        f'<td><span class="time">{html.escape(time_value)}</span>'
                        f'<small class="duration">{html.escape(duration)}</small></td>'
                        f'<td class="reports">{reports}</td>'
                        f'<td class="actions"><button type="button" class="toggle" '
                        f'data-enabled="{str(record["enabled"]).lower()}" '
                        f'data-id="{html.escape(task_id, quote=True)}" '
                        f'title="{"Stop add-on" if record["enabled"] else "Activate add-on"}" '
                        f'aria-label="{"Stop add-on" if record["enabled"] else "Activate add-on"}">'
                        f'{"■" if record["enabled"] else "●"}</button>'
                        f'<button type="button" class="run" data-id="{html.escape(task_id, quote=True)}"'
                        f'{" disabled" if not record["enabled"] else ""} '
                        f'aria-label="Run {html.escape(task["name"], quote=True)}">▶</button></td>'
                        "</tr>"
                    )
                page = (
                    "<!doctype html><html><head><meta charset=\"utf-8\">"
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    "<title>Task manager</title><style>"
                    "*{box-sizing:border-box}body{margin:0;padding:10px;font:14px "
                    "system-ui,sans-serif;background:#101820;color:#d9e2e8}"
                    "header{display:flex;justify-content:space-between;align-items:center;gap:5px;"
                    "flex-wrap:nowrap;border-bottom:1px solid #40515d;margin-bottom:8px;"
                    "padding-bottom:5px}.brand,.summary,.counts,.clockline{display:flex;"
                    "align-items:center;gap:4px}.brand{min-width:0;flex-shrink:0}"
                    "h1{font-size:12px;font-weight:700;white-space:nowrap;margin:0}"
                    "small{display:block;color:#9aabb5;font-size:11px}"
                    ".reload{width:29px;height:29px;padding:0;"
                    "display:grid;place-items:center;font-size:18px}"
                    ".counts{gap:4px}.counter{height:29px;min-width:40px;padding:2px 6px;"
                    "display:flex;align-items:center;justify-content:center;gap:5px;border:1px solid}"
                    ".counter i{width:9px;height:9px;border:1px solid currentColor;border-radius:50%;"
                    "display:inline-block}.success{color:#70d39b}.failure{color:#ff8585}"
                    ".active{color:#f2a65a}.clock{font-size:12px;font-variant-numeric:tabular-nums;"
                    "white-space:nowrap;color:#d9e2e8}.address{white-space:nowrap;"
                    "font-size:12px;color:#b9c9d2}.summary{min-width:0;flex:1;"
                    "justify-content:flex-end;gap:4px}.clockline{gap:4px}"
                    ".table-wrap{max-width:100%;overflow-x:auto}"
                    "table{width:100%;border-collapse:collapse}th,td{text-align:left;"
                    "padding:7px 6px;border-bottom:1px solid #293943;vertical-align:top}"
                    "th{font-weight:600}.reports{overflow-wrap:anywhere;color:#b9c9d2}"
                    "details{margin-top:4px;color:#9aabb5;font-size:11px}"
                    "summary{cursor:pointer}pre{max-height:160px;overflow:auto;white-space:pre-wrap;"
                    "overflow-wrap:anywhere;background:#0b1116;padding:5px;margin:3px 0}"
                    "button{background:transparent;color:#d9e2e8;border:1px solid #56707d;"
                    "border-radius:0;padding:5px 9px;font:inherit;font-weight:700;cursor:pointer}"
                    "button:disabled{opacity:.35;cursor:default}.actions{white-space:nowrap;"
                    "vertical-align:middle}.actions button{height:38px;min-width:38px;padding:3px 6px;"
                    "margin-left:4px;vertical-align:middle}"
                    ".toggle{color:#ff8585;border-color:#ff8585}.toggle[data-enabled=false]{"
                    "height:38px;min-width:38px;color:#70d39b;border-color:#70d39b;"
                    "font-size:14px;line-height:1}.run{color:#70d39b;border-color:#70d39b}"
                    ".ok{color:#70d39b}.failed,.timeout,.start-error,"
                    ".interrupted,.stopped{color:#ff8585}"
                    ".running{color:#f2c66d}.never{color:#9aabb5}"
                    ".disabled{color:#9aabb5}"
                    "@media(max-width:480px){body{padding:7px;font-size:12px}"
                    "header{gap:5px;flex-wrap:wrap}.brand,.summary,.clockline{gap:4px}"
                    ".summary{flex:0 0 100%;width:100%;min-width:0;"
                    "justify-content:space-between}.summary>span{display:none}h1{font-size:11px}"
                    ".clock{font-size:11px}.address{font-size:11px}"
                    ".counter{height:26px;min-width:32px;padding:2px 4px}"
                    ".counter i{width:8px;height:8px}th,td{padding:6px 3px}th small{font-size:10px}"
                    "td:nth-child(3){white-space:nowrap}.reports{font-size:11px}"
                    "button{padding:5px 6px}.actions button{height:38px;min-width:38px}}"
                    "@media(max-width:380px){.summary,.clockline{gap:2px}"
                    "h1,.clock,.address{font-size:10px}.summary{flex-wrap:nowrap}"
                    ".counts{width:auto;gap:2px}.counter{height:24px;min-width:26px;padding:2px}"
                    ".counter i{width:7px;height:7px}}"
                    "</style></head><body><header><div class=\"brand\">"
                    '<button type="button" id="reload" class="reload" aria-label="Reload page" '
                    'title="Reload page">&#8635;</button><h1>TASK MANAGER</h1></div>'
                    '<div class="summary"><div class="clockline">'
                    f'<span class="address">{html.escape(address)}:{server.server_port}</span>'
                    '<span>|</span><time class="clock" id="clock"></time>'
                    '</div><span>|</span><div class="counts">'
                    '<div class="counter success" title="Successful add-ons"><i></i>'
                    '<span id="success-count">0</span></div>'
                    '<div class="counter failure" title="Failed add-ons"><i></i>'
                    '<span id="failure-count">0</span></div>'
                    '<div class="counter active" title="Running add-ons"><i></i>'
                    '<span id="running-count">0</span></div></div>'
                    '</div></header>'
                    "<div class=\"table-wrap\"><table><thead><tr><th>ADD-ON</th><th>STATE</th><th>TIME</th>"
                    "<th>REPORTED DATA</th><th></th></tr></thead><tbody>"
                    + "".join(rows)
                    + "</tbody></table></div><script>"
                    "const statusClasses={OK:'ok',FAILED:'failed',TIMEOUT:'timeout',"
                    "'START ERROR':'start-error',INTERRUPTED:'interrupted',NEVER:'never',"
                    "STOPPED:'stopped',RUNNING:'running',DISABLED:'disabled'};"
                    "function updateClock(){const d=new Date();const p=n=>String(n).padStart(2,'0');"
                    "document.getElementById('clock').textContent=d.getFullYear()+'-'+p(d.getMonth()+1)"
                    "+'-'+p(d.getDate())+' '+p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds());}"
                    "function setToggle(button,enabled){button.dataset.enabled=enabled;"
                    "button.textContent=enabled?'■':'●';button.title=enabled?'Stop add-on':"
                    "'Activate add-on';button.setAttribute('aria-label',enabled?'Stop add-on':'Activate add-on');"
                    "const run=button.parentElement.querySelector('.run');"
                    "run.disabled=!enabled;}"
                    "async function post(path,body){const response=await fetch(path,{method:'POST',"
                    "headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});"
                    "if(!response.ok)throw new Error('Request failed');}"
                    "document.getElementById('reload').addEventListener('click',()=>location.reload());"
                    "document.querySelectorAll('.toggle').forEach(button=>button.addEventListener("
                    "'click',async()=>{const enabled=button.dataset.enabled!=='true';"
                    "try{await post('/api/enabled/'+encodeURIComponent(button.dataset.id),{enabled});"
                    "setToggle(button,enabled);await updateStatus();}catch(error){}}));"
                    "document.querySelectorAll('.run').forEach(button=>button.addEventListener("
                    "'click',async()=>{button.disabled=true;try{await post('/api/run/'+"
                    "encodeURIComponent(button.dataset.id),{});await updateStatus();}"
                    "catch(error){}finally{button.disabled=button.parentElement.querySelector("
                    "'.toggle').dataset.enabled!=='true';}}));"
                    "async function updateStatus(){try{const response=await fetch('/api/status',"
                    "{cache:'no-store'});if(!response.ok)return;const tasks=await response.json();"
                    "let success=0,failed=0,running=0;"
                    "for(const task of tasks){const row=Array.from(document.querySelectorAll("
                    "'tr[data-task]')).find(item=>item.dataset.task===task.id);"
                    "if(task.enabled){if(task.state==='RUNNING')running++;"
                    "else if(task.state==='OK')success++;else if(['FAILED','TIMEOUT',"
                    "'START ERROR','INTERRUPTED','STOPPED'].includes(task.state))failed++;}"
                    "if(!row)continue;const state=row.querySelector('.state');"
                    "const time=row.querySelector('.time');const duration=row.querySelector("
                    "'.duration');const reports=row.querySelector('.reports');"
                    "const signature=JSON.stringify(task);if(row.dataset.status===signature)continue;"
                    "row.dataset.status=signature;state.textContent=task.state;"
                    "state.className='state '+(statusClasses[task.state]||'failed');"
                    "time.textContent=task.time;duration.textContent=task.duration;"
                    "reports.textContent=task.reports;const toggle=row.querySelector('.toggle');"
                    "if((toggle.dataset.enabled==='true')!==task.enabled)setToggle(toggle,task.enabled);"
                    "}"
                    "document.getElementById('success-count').textContent=success;"
                    "document.getElementById('failure-count').textContent=failed;"
                    "document.getElementById('running-count').textContent=running;"
                    "}catch(error){}}"
                    "updateClock();updateStatus();setInterval(updateClock,1000);"
                    "setInterval(updateStatus,3000);"
                    "</script></body></html>"
                )
                self._respond(200, page, "text/html; charset=utf-8")

            def do_POST(self):
                path = urlsplit(self.path).path
                if path.startswith("/api/run/") and "/" not in path[len("/api/run/"):]:
                    task_id = unquote(path[len("/api/run/"):])
                    result = dashboard.trigger(task_id)
                    status = 202 if result == "queued" else (
                        409 if result in ("running", "disabled") else 404
                    )
                    self._respond(status, result)
                    return
                prefix = "/api/enabled/"
                if path.startswith(prefix) and "/" not in path[len(prefix):]:
                    task_id = unquote(path[len(prefix):])
                    try:
                        size = int(self.headers.get("Content-Length", "0"))
                        if size < 1 or size > MAX_REQUEST_SIZE:
                            raise ValueError("invalid request size")
                        payload = json.loads(self.rfile.read(size))
                    except (ValueError, json.JSONDecodeError):
                        self._respond(400, "Expected an enabled boolean")
                        return
                    if not isinstance(payload, dict) or not isinstance(
                        payload.get("enabled"), bool
                    ):
                        self._respond(400, "Expected an enabled boolean")
                        return
                    result = dashboard.set_enabled(task_id, payload["enabled"])
                    self._respond(200 if result == "ok" else 404, result)
                    return
                prefix = "/api/report/"
                if path.startswith(prefix) and "/" not in path[len(prefix):]:
                    task_id = unquote(path[len(prefix):])
                    try:
                        size = int(self.headers.get("Content-Length", "0"))
                        if size < 1 or size > MAX_REQUEST_SIZE:
                            raise ValueError("invalid request size")
                        payload = json.loads(self.rfile.read(size))
                    except (ValueError, json.JSONDecodeError):
                        self._respond(400, "Expected a small JSON object")
                        return
                    if (
                        not isinstance(payload, dict)
                        or not isinstance(payload.get("key"), str)
                        or not isinstance(payload.get("value"), str)
                        or not payload["key"]
                        or len(payload["key"]) > MAX_KEY_LENGTH
                        or len(payload["value"]) > MAX_VALUE_LENGTH
                    ):
                        self._respond(400, "key/value must be strings within size limits")
                        return
                    result = dashboard.report(task_id, payload["key"], payload["value"])
                    if result != "ok":
                        self._respond(404 if result == "unknown" else 409, result)
                        return
                    self._respond(204, "")
                    return
                self._respond(404, "Not found")

        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        server.daemon_threads = True
        threading.Thread(
            target=lambda: server.serve_forever(poll_interval=5),
            daemon=True,
        ).start()
        return server


def state_class(state):
    return {
        "OK": "ok",
        "FAILED": "failed",
        "TIMEOUT": "timeout",
        "START ERROR": "start-error",
        "INTERRUPTED": "interrupted",
        "STOPPED": "stopped",
        "NEVER": "never",
        "RUNNING": "running",
        "DISABLED": "disabled",
    }.get(state, "failed")
