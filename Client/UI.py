
import asyncio
import json
import time
import webbrowser

import aiohttp
from aiohttp import web, WSMsgType


# ==========================================
# CONFIGURATION
# ==========================================

ESP_URL = "ws://192.168.4.1:80/ws"

UI_HOST = "127.0.0.1"
UI_PORT = 8000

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

    let ws = null;

    function addLog(message) {
        const time = new Date().toLocaleTimeString();

        logElement.textContent +=
            "[" + time + "] " + message + "\\n";

        logElement.scrollTop = logElement.scrollHeight;
    }

    function connectUI() {
        ws = new WebSocket(
            "ws://" + location.host + "/ws/ui"
        );

        ws.onopen = () => {
            uiStatus.textContent = "Đã kết nối";
            addLog("Đã kết nối giao diện");
        };

        ws.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);

                if (data.status) {
                    addLog(data.status);

                    if (data.status.includes("ESP32 da ket noi")) {
                        espStatus.textContent = "Đã kết nối";
                    }

                    if (data.status.includes("ESP32 mat ket noi")) {
                        espStatus.textContent = "Mất kết nối";
                    }
                }

            } catch (error) {
                addLog("Lỗi dữ liệu: " + event.data);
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

    function sendCommand(command) {
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            addLog("Giao diện chưa kết nối");
            return;
        }

        const data = {
            cmd: command
        };

        ws.send(JSON.stringify(data));

        addLog("Gửi lệnh: " + command);
    }

    // ==========================================
    // TAY CẦM (Gamepad API - đọc ngay trên trang web)
    // Mapping chuẩn: A0 B1 X2 Y3 LB4 RB5 LT6 RT7 Back8 Start9 L3 10 R3 11
    //                D-pad: lên 12, xuống 13, trái 14, phải 15
    // ==========================================
    const PAD_BTN = ["A", "B", "X", "Y", "LB", "RB", "LT", "RT", "Back", "Start", "L3", "R3"];
    const PAD_DEADZONE = 0.3;
    const PAD_KEEPALIVE = 300;
    const padStatus = document.getElementById("padStatus");

    let lastCmd = null;
    let lastSent = 0;
    let lastPadId = null;

    function dz(v) {
        return Math.abs(v) < 0.12 ? 0 : v;
    }

    function r2(n) {
        return Math.round(n * 100) / 100;
    }

    function highlight(cmd) {
        ["len", "xuong", "trai", "phai", "dung"].forEach((c) => {
            document.getElementById("btn-" + c).classList.toggle("active", c === cmd);
        });
    }

    function getPad() {
        const pads = navigator.getGamepads ? navigator.getGamepads() : [];
        for (const p of pads) {
            if (p && p.connected) return p;
        }
        return null;
    }

    function sendJSON(data) {
        if (!ws || ws.readyState !== WebSocket.OPEN) return;
        ws.send(JSON.stringify(data));
    }

    function pollPad() {
        const p = getPad();

        if (!p) {
            if (lastPadId !== null) {
                lastPadId = null;
                padStatus.textContent = "Mất tay cầm";
                addLog("Mất tay cầm");
            }
            if (lastCmd !== null && lastCmd !== "dung") {
                sendJSON({ cmd: "dung" });
                lastCmd = "dung";
                highlight("dung");
            }
            return;
        }

        if (lastPadId !== p.id) {
            lastPadId = p.id;
            padStatus.textContent = p.id.slice(0, 40) +
                (p.mapping === "standard" ? "" : " (mapping không chuẩn)");
            addLog("Tay cầm: " + p.id);
        }

        const b = (i) => (p.buttons[i] && p.buttons[i].pressed ? 1 : 0);
        const v = (i) => (p.buttons[i] ? p.buttons[i].value : 0);

        const lx = dz(p.axes[0] || 0), ly = dz(p.axes[1] || 0);
        const rx = dz(p.axes[2] || 0), ry = dz(p.axes[3] || 0);
        const dx = b(15) - b(14);   // phải - trái
        const dy = b(12) - b(13);   // lên - xuống

        const btn = [];
        for (let i = 0; i < PAD_BTN.length; i++) {
            if (b(i)) btn.push(PAD_BTN[i]);
        }

        let cmd = "dung";
        if (dy === 1) cmd = "len";
        else if (dy === -1) cmd = "xuong";
        else if (dx === -1) cmd = "trai";
        else if (dx === 1) cmd = "phai";
        else if (Math.max(Math.abs(lx), Math.abs(ly)) > PAD_DEADZONE) {
            if (Math.abs(ly) >= Math.abs(lx)) cmd = ly < 0 ? "len" : "xuong";
            else cmd = lx < 0 ? "trai" : "phai";
        }

        // Nút A hoặc B = dừng khẩn cấp
        if (b(0) || b(1)) cmd = "dung";

        highlight(cmd);

        const now = Date.now();
        if (cmd !== lastCmd || now - lastSent > PAD_KEEPALIVE) {
            sendJSON({
                cmd: cmd,
                lx: r2(lx), ly: r2(-ly),
                rx: r2(rx), ry: r2(-ry),
                lt: r2(v(6)), rt: r2(v(7)),
                dpad: [dx, dy],
                btn: btn
            });
            if (cmd !== lastCmd) addLog("Tay cầm -> " + cmd);
            lastCmd = cmd;
            lastSent = now;
        }
    }

    window.addEventListener("gamepadconnected", (e) => {
        addLog("Phát hiện tay cầm: " + e.gamepad.id);
    });

    setInterval(pollPad, 33);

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

    await ws.send_json({
        "status": "Đã kết nối máy tính"
    })

    if esp is not None and not esp.closed:
        await ws.send_json({
            "status": "ESP32 da ket noi"
        })
    else:
        await ws.send_json({
            "status": "ESP32 chua ket noi"
        })

    try:
        async for msg in ws:

            if msg.type == WSMsgType.TEXT:
                log("UI ->", msg.data)

                if esp is None or esp.closed:
                    await ws.send_json({
                        "status": "ESP32 chưa kết nối"
                    })
                    continue

                try:
                    await esp.send_str(msg.data)

                except Exception as e:
                    log("SEND ESP32 ERROR:", repr(e))

                    await ws.send_json({
                        "status": "Không gửi được lệnh tới ESP32"
                    })

            elif msg.type == WSMsgType.ERROR:
                log("UI WEBSOCKET ERROR:", ws.exception())
                break

    finally:
        uis.discard(ws)

        log("UI DISCONNECTED | TOTAL:", len(uis))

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

                    await broadcast({
                        "status": "ESP32 da ket noi"
                    })

                    async for msg in ws:

                        if msg.type == WSMsgType.TEXT:
                            log("ESP32 ->", msg.data)

                            try:
                                data = json.loads(msg.data)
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

                await broadcast({
                    "status": "ESP32 mat ket noi"
                })

            await asyncio.sleep(2)


# ==========================================
# BACKGROUND TASKS
# ==========================================

async def background(app):

    async def status_loop():
        while True:
            connected = (
                esp is not None
                and not esp.closed
            )

            log(
                "STATUS | ESP32:",
                connected,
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
        "http://127.0.0.1:8000"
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
