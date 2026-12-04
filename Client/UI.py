import asyncio
import json
import time
import webbrowser

import aiohttp
from aiohttp import web, WSMsgType


# ==========================================
# CONFIGURATION
# ==========================================
# GIAO THUC (dong bo voi Car_Controller.py)
#   Trinh duyet -> PC  : {"cmd": "len|xuong|trai|phai|dung"}
#   PC -> ESP          : {"cmd": ...}   (PC loc/kiem tra, bo cac truong thua)
#   ESP -> PC -> Web   : {"type":"ack"|"error"|"failsafe", ...}
#   PC -> Web          : {"type":"link","esp":true|false,"msg":"..."}

ESP_URL = "ws://192.168.4.1:80/ws"

UI_HOST = "127.0.0.1"
UI_PORT = 8000

VALID_CMDS = {"len", "xuong", "trai", "phai", "dung"}

esp = None
uis = set()


# ==========================================
# HTML INTERFACE
# ==========================================

HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">

    <title>ESP32 Car Controller</title>

    <style>
        body {
            font-family: Arial, sans-serif;
            max-width: 500px;
            margin: 30px auto;
            padding: 15px;
        }

        h2 {
            text-align: center;
        }

        .status {
            padding: 12px;
            background: #eee;
            border-radius: 6px;
            margin-bottom: 20px;
        }

        .controls {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 10px;
        }

        button {
            padding: 20px 5px;
            font-size: 16px;
            cursor: pointer;
        }

        .stop {
            background: #e74c3c;
            color: white;
            border: none;
        }

        button.active {
            outline: 4px solid #2ecc71;
            outline-offset: -4px;
            background: #3498db;
            color: white;
        }

        .stop.active {
            background: #c0392b;
        }

        #log {
            background: #111;
            color: #0f0;
            padding: 12px;
            height: 180px;
            overflow-y: auto;
            white-space: pre-wrap;
            margin-top: 20px;
        }
    </style>
</head>

<body>

    <h2>ESP32 CAR</h2>

    <div class="status">
        <div>Giao diện: <span id="uiStatus">Đang kết nối...</span></div>
        <div>ESP32: <span id="espStatus">Chưa kết nối</span></div>
        <div>Tay cầm: <span id="padStatus">Chưa thấy (bấm 1 nút trên tay cầm)</span></div>
    </div>

    <div class="controls">
        <div></div>
        <button id="btn-len" onclick="sendCommand('len')">LÊN</button>
        <div></div>

        <button id="btn-trai" onclick="sendCommand('trai')">TRÁI</button>
        <button id="btn-dung" class="stop" onclick="sendCommand('dung')">DỪNG</button>
        <button id="btn-phai" onclick="sendCommand('phai')">PHẢI</button>

        <div></div>
        <button id="btn-xuong" onclick="sendCommand('xuong')">XUỐNG</button>
        <div></div>
    </div>

    <pre id="log"></pre>

<script>
    const logElement = document.getElementById("log");
    const uiStatus = document.getElementById("uiStatus");
    const espStatus = document.getElementById("espStatus");
    const padStatus = document.getElementById("padStatus");

    const KEEPALIVE_MS = 300;   // phải nhỏ hơn CMD_TIMEOUT_MS bên ESP32 (1000ms)

    let ws = null;

    // Trạng thái lệnh: nút bấm (manual) và tay cầm (pad) được gộp lại thành 1 lệnh duy nhất
    let manualCmd = "dung";
    let padCmd = "dung";
    let lastCmd = null;
    let lastSent = 0;
    let lastPadId = null;

    function addLog(message) {
        const time = new Date().toLocaleTimeString();
        logElement.textContent += "[" + time + "] " + message + "\\n";
        logElement.scrollTop = logElement.scrollHeight;
    }

    function setEsp(connected) {
        espStatus.textContent = connected ? "Đã kết nối" : "Mất kết nối";
    }

    function highlight(cmd) {
        ["len", "xuong", "trai", "phai", "dung"].forEach((c) => {
            document.getElementById("btn-" + c).classList.toggle("active", c === cmd);
        });
    }

    // ==========================================
    // WEBSOCKET TỚI MÁY TÍNH
    // ==========================================
    function connectUI() {
        ws = new WebSocket("ws://" + location.host + "/ws/ui");

        ws.onopen = () => {
            uiStatus.textContent = "Đã kết nối";
            addLog("Đã kết nối giao diện");
            lastCmd = null;   // buộc gửi lại lệnh hiện tại
        };

        ws.onmessage = (event) => {
            let data;
            try {
                data = JSON.parse(event.data);
            } catch (error) {
                addLog("Lỗi dữ liệu: " + event.data);
                return;
            }

            switch (data.type) {
                case "link":
                    setEsp(!!data.esp);
                    if (data.msg) addLog(data.msg);
                    break;

                case "ack":
                    addLog("ESP32 đã nhận lệnh: " + data.cmd);
                    break;

                case "failsafe":
                    // ESP32 tự dừng vì mất keepalive -> đồng bộ lại giao diện
                    manualCmd = "dung";
                    lastCmd = "dung";
                    highlight("dung");
                    addLog("FAILSAFE: " + (data.msg || "xe đã dừng"));
                    break;

                case "error":
                    addLog("Lỗi: " + (data.msg || "không rõ") +
                           (data.cmd ? " (" + data.cmd + ")" : ""));
                    break;

                default:
                    addLog("Gói tin lạ: " + event.data);
            }
        };

        ws.onclose = () => {
            uiStatus.textContent = "Mất kết nối";
            addLog("Mất kết nối giao diện");
            setTimeout(connectUI, 2000);
        };

        ws.onerror = () => {
            addLog("Lỗi WebSocket giao diện");
        };
    }

    function sendJSON(data) {
        if (!ws || ws.readyState !== WebSocket.OPEN) return false;
        ws.send(JSON.stringify(data));
        return true;
    }

    // Bấm nút trên màn hình: đặt lệnh "giữ" (nhấn LÊN là chạy tới khi nhấn DỪNG)
    function sendCommand(command) {
        manualCmd = command;
        tick();
    }

    // ==========================================
    // TAY CẦM (Gamepad API)
    // Mapping chuẩn: A0 B1 ... D-pad: lên 12, xuống 13, trái 14, phải 15
    // ==========================================
    const PAD_DEADZONE = 0.3;

    function dz(v) {
        return Math.abs(v) < 0.12 ? 0 : v;
    }

    function getPad() {
        const pads = navigator.getGamepads ? navigator.getGamepads() : [];
        for (const p of pads) {
            if (p && p.connected) return p;
        }
        return null;
    }

    function readPad() {
        const p = getPad();

        if (!p) {
            if (lastPadId !== null) {
                lastPadId = null;
                padStatus.textContent = "Mất tay cầm";
                addLog("Mất tay cầm");
            }
            return "dung";
        }

        if (lastPadId !== p.id) {
            lastPadId = p.id;
            padStatus.textContent = p.id.slice(0, 40) +
                (p.mapping === "standard" ? "" : " (mapping không chuẩn)");
            addLog("Tay cầm: " + p.id);
        }

        const b = (i) => (p.buttons[i] && p.buttons[i].pressed ? 1 : 0);

        const lx = dz(p.axes[0] || 0), ly = dz(p.axes[1] || 0);
        const dx = b(15) - b(14);   // phải - trái
        const dy = b(12) - b(13);   // lên - xuống

        // Nút A hoặc B = dừng khẩn cấp (xoá luôn lệnh từ nút bấm)
        if (b(0) || b(1)) {
            manualCmd = "dung";
            return "dung";
        }

        if (dy === 1) return "len";
        if (dy === -1) return "xuong";
        if (dx === -1) return "trai";
        if (dx === 1) return "phai";

        if (Math.max(Math.abs(lx), Math.abs(ly)) > PAD_DEADZONE) {
            if (Math.abs(ly) >= Math.abs(lx)) return ly < 0 ? "len" : "xuong";
            return lx < 0 ? "trai" : "phai";
        }

        return "dung";
    }

    // ==========================================
    // VÒNG LẶP CHÍNH: gộp nguồn lệnh + gửi keepalive
    // Tay cầm đang điều khiển (khác "dung") thì ưu tiên; ngược lại dùng lệnh từ nút bấm.
    // ==========================================
    function tick() {
        padCmd = readPad();
        const cmd = padCmd !== "dung" ? padCmd : manualCmd;

        highlight(cmd);

        const now = Date.now();
        if (cmd !== lastCmd || now - lastSent > KEEPALIVE_MS) {
            if (sendJSON({ cmd: cmd })) {
                if (cmd !== lastCmd) addLog("Gửi lệnh: " + cmd);
                lastCmd = cmd;
                lastSent = now;
            }
        }
    }

    window.addEventListener("gamepadconnected", (e) => {
        addLog("Phát hiện tay cầm: " + e.gamepad.id);
    });

    setInterval(tick, 33);

    connectUI();
</script>

</body>
</html>
"""


# ==========================================
# LOGGING
# ==========================================

def log(*args):
    print(
        time.strftime("[%H:%M:%S]"),
        *args,
        flush=True
    )


# ==========================================
# BROADCAST TO BROWSER CLIENTS
# ==========================================

async def broadcast(data):
    disconnected = []

    for ws in list(uis):
        try:
            await ws.send_json(data)

        except Exception:
            disconnected.append(ws)

    for ws in disconnected:
        uis.discard(ws)


def esp_online():
    return esp is not None and not esp.closed


def link_msg(msg=None):
    return {"type": "link", "esp": esp_online(), "msg": msg}


async def send_to_esp(cmd):
    """Gui {"cmd": ...} toi ESP32. Tra ve True neu gui duoc."""
    if not esp_online():
        return False
    try:
        await esp.send_str(json.dumps({"cmd": cmd}))
        return True
    except Exception as e:
        log("SEND ESP32 ERROR:", repr(e))
        return False


# ==========================================
# HTTP PAGE
# ==========================================

async def index(request):
    return web.Response(
        text=HTML,
        content_type="text/html"
    )


# ==========================================
# BROWSER WEBSOCKET
# ==========================================

async def ws_ui(request):
    ws = web.WebSocketResponse(
        heartbeat=20
    )

    await ws.prepare(request)

    uis.add(ws)

    log("UI CONNECTED | TOTAL:", len(uis))

    await ws.send_json(link_msg(
        "ESP32 đã kết nối" if esp_online() else "ESP32 chưa kết nối"
    ))

    try:
        async for msg in ws:

            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                    cmd = data.get("cmd") if isinstance(data, dict) else None
                except Exception:
                    cmd = None

                if cmd not in VALID_CMDS:
                    await ws.send_json({
                        "type": "error",
                        "msg": "lệnh không hợp lệ",
                        "cmd": cmd
                    })
                    continue

                if not esp_online():
                    await ws.send_json({
                        "type": "error",
                        "msg": "ESP32 chưa kết nối",
                        "cmd": cmd
                    })
                    continue

                if not await send_to_esp(cmd):
                    await ws.send_json({
                        "type": "error",
                        "msg": "không gửi được lệnh tới ESP32",
                        "cmd": cmd
                    })

            elif msg.type == WSMsgType.ERROR:
                log("UI WEBSOCKET ERROR:", ws.exception())
                break

    finally:
        uis.discard(ws)

        log("UI DISCONNECTED | TOTAL:", len(uis))

        # Khong con giao dien nao -> dung xe ngay (khong cho ESP32 timeout)
        if not uis:
            await send_to_esp("dung")

    return ws


# ==========================================
# CONNECT TO ESP32
# ==========================================

async def esp_loop():
    global esp

    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=5
    )

    async with aiohttp.ClientSession(
        timeout=timeout
    ) as session:

        while True:
            connected = False

            try:
                log("CONNECTING TO ESP32:", ESP_URL)

                async with session.ws_connect(
                    ESP_URL,
                    heartbeat=15,
                    receive_timeout=None,
                    max_msg_size=1024
                ) as ws:

                    esp = ws
                    connected = True

                    log("ESP32 CONNECTED")

                    await broadcast(link_msg("ESP32 đã kết nối"))

                    async for msg in ws:

                        if msg.type == WSMsgType.TEXT:
                            log("ESP32 ->", msg.data)

                            try:
                                data = json.loads(msg.data)

                                if not isinstance(data, dict):
                                    raise ValueError("not an object")

                                await broadcast(data)

                            except Exception as e:
                                log("INVALID ESP32 JSON:", repr(e))

                        elif msg.type == WSMsgType.ERROR:
                            log("ESP32 WEBSOCKET ERROR:", ws.exception())
                            break

                        elif msg.type in (
                            WSMsgType.CLOSED,
                            WSMsgType.CLOSE
                        ):
                            break

            except Exception as e:
                log("ESP32 CONNECTION ERROR:", repr(e))

            finally:
                esp = None

            if connected:
                log("ESP32 DISCONNECTED")

                await broadcast(link_msg("ESP32 mất kết nối"))

            await asyncio.sleep(2)


# ==========================================
# BACKGROUND TASKS
# ==========================================

async def background(app):

    async def status_loop():
        while True:
            log(
                "STATUS | ESP32:",
                esp_online(),
                "| UI CLIENTS:",
                len(uis)
            )

            await asyncio.sleep(5)

    tasks = [
        asyncio.create_task(esp_loop()),
        asyncio.create_task(status_loop())
    ]

    asyncio.get_running_loop().call_later(
        1,
        webbrowser.open,
        "http://127.0.0.1:%d" % UI_PORT
    )

    yield

    for task in tasks:
        task.cancel()

    await asyncio.gather(
        *tasks,
        return_exceptions=True
    )


# ==========================================
# APPLICATION
# ==========================================

app = web.Application()

app.add_routes([
    web.get("/", index),
    web.get("/ws/ui", ws_ui)
])

app.cleanup_ctx.append(background)


if __name__ == "__main__":
    log("STARTING ESP32 CAR UI")

    web.run_app(
        app,
        host=UI_HOST,
        port=UI_PORT
    )
