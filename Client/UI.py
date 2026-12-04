
import asyncio
import json
import os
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
controller_status = "Chưa kết nối"
controller_last_command = None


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
            touch-action: none;
            user-select: none;
            -webkit-user-select: none;
        }

        .stop {
            background: #e74c3c;
            color: white;
            border: none;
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
        <div>Controller: <span id="controllerStatus">Chưa kết nối</span></div>
    </div>

    <div class="controls">
        <div></div>
        <button type="button" data-command="len">LÊN</button>
        <div></div>

        <button type="button" data-command="trai">TRÁI</button>
        <button type="button" class="stop" onclick="sendCommand('dung')">DỪNG</button>
        <button type="button" data-command="phai">PHẢI</button>

        <div></div>
        <button type="button" data-command="xuong">XUỐNG</button>
        <div></div>
    </div>

    <pre id="log"></pre>

<script>
    const logElement = document.getElementById("log");
    const uiStatus = document.getElementById("uiStatus");
    const espStatus = document.getElementById("espStatus");
    const controllerStatus = document.getElementById("controllerStatus");

    let ws = null;
    let activePointerId = null;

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
            sendCommand("dung");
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

                if (data.controller) {
                    controllerStatus.textContent = data.controller;
                    addLog("Controller: " + data.controller);
                }

            } catch (error) {
                addLog("Lỗi dữ liệu: " + event.data);
            }
        };

        ws.onclose = () => {
            uiStatus.textContent = "Mất kết nối";
            addLog("Mất kết nối giao diện");
            activePointerId = null;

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

    function stopActiveControl(pointerId) {
        if (activePointerId === null || activePointerId !== pointerId) {
            return;
        }

        activePointerId = null;
        sendCommand("dung");
    }

    document.querySelectorAll(".controls button[data-command]").forEach((button) => {
        button.addEventListener("pointerdown", (event) => {
            if (event.pointerType === "mouse" && event.button !== 0) {
                return;
            }

            event.preventDefault();

            if (activePointerId !== null) {
                return;
            }

            activePointerId = event.pointerId;
            button.setPointerCapture(event.pointerId);
            sendCommand(button.dataset.command);
        });

        button.addEventListener("pointerup", (event) => {
            stopActiveControl(event.pointerId);
        });

        button.addEventListener("pointercancel", (event) => {
            stopActiveControl(event.pointerId);
        });

        button.addEventListener("lostpointercapture", (event) => {
            stopActiveControl(event.pointerId);
        });
    });

    window.addEventListener("blur", () => {
        if (activePointerId !== null) {
            stopActiveControl(activePointerId);
        }
    });

    document.addEventListener("visibilitychange", () => {
        if (document.hidden && activePointerId !== null) {
            stopActiveControl(activePointerId);
        }
    });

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


async def set_controller_status(status):
    global controller_status

    if controller_status == status:
        return

    controller_status = status
    log("CONTROLLER:", status)
    await broadcast({
        "controller": status
    })


async def send_motor_command(command):
    if esp is None or esp.closed:
        return False

    try:
        await esp.send_str(json.dumps({
            "cmd": command
        }))
    except Exception as e:
        log("SEND CONTROLLER COMMAND ERROR:", repr(e))
        return False

    log("CONTROLLER -> ESP32:", command)
    return True


def get_controller_command(joystick):
    x_axis = joystick.get_axis(0) if joystick.get_numaxes() > 0 else 0
    y_axis = joystick.get_axis(1) if joystick.get_numaxes() > 1 else 0

    if joystick.get_numhats():
        hat_x, hat_y = joystick.get_hat(0)

        if hat_y > 0:
            return "len"
        if hat_y < 0:
            return "xuong"
        if hat_x < 0:
            return "trai"
        if hat_x > 0:
            return "phai"

    deadzone = 0.5

    if max(abs(x_axis), abs(y_axis)) < deadzone:
        return "dung"

    if abs(y_axis) >= abs(x_axis):
        return "len" if y_axis < 0 else "xuong"

    return "trai" if x_axis < 0 else "phai"


async def controller_loop():
    global controller_last_command

    os.environ.setdefault(
        "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",
        "1"
    )

    try:
        import pygame
    except ImportError as e:
        await set_controller_status("Thiếu pygame-ce")
        log("CONTROLLER DISABLED: install pygame-ce:", repr(e))
        return

    try:
        pygame.init()
        pygame.joystick.init()
    except pygame.error as e:
        await set_controller_status("Lỗi khởi tạo")
        log("CONTROLLER INIT ERROR:", repr(e))
        pygame.quit()
        return

    joystick = None

    try:
        while True:
            command = "dung"

            try:
                pygame.event.pump()

                if pygame.joystick.get_count() == 0:
                    if joystick is not None:
                        joystick = None
                        await set_controller_status("Đã ngắt kết nối")
                else:
                    if joystick is None:
                        joystick = pygame.joystick.Joystick(0)
                        await set_controller_status(
                            "Đã kết nối: " + joystick.get_name()
                        )
                        log(
                            "AXES:", joystick.get_numaxes(),
                            "| BUTTONS:", joystick.get_numbuttons(),
                            "| HATS:", joystick.get_numhats()
                        )

                    command = get_controller_command(joystick)

            except pygame.error as e:
                joystick = None
                await set_controller_status("Lỗi đọc controller")
                log("CONTROLLER READ ERROR:", repr(e))

            if command != controller_last_command:
                if await send_motor_command(command):
                    controller_last_command = command

            await asyncio.sleep(1 / 30)

    finally:
        pygame.quit()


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

    await ws.send_json({
        "controller": controller_status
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
    global esp, controller_last_command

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
                controller_last_command = None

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
        asyncio.create_task(status_loop()),
        asyncio.create_task(controller_loop())
    ]

    asyncio.get_running_loop().call_later(
        1,
        webbrowser.open,
        "http://127.0.0.1:8000"
    )

    yield

    await send_motor_command("dung")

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
