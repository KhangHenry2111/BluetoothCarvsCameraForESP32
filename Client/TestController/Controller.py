"""
Đọc tay cầm -> tạo JSON -> gửi qua WebSocket tới ESP32.

pip install pygame-ce aiohttp
python ControllerBridge.py   (Ctrl+C để thoát)

Máy tính phải đang kết nối WiFi "ESP32-CAR" của ESP32 (WifiHost.py).
JSON gửi đi tương thích với WifiHost.py: {"cmd": "len|xuong|trai|phai|dung", ...}
Các trường thêm (lx, ly, rx, ry, lt, rt, dpad, btn) là trạng thái tay cầm, ESP32 hiện tại sẽ bỏ qua.
"""
import asyncio
import json
import os
import time

os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"  # nhận input khi cửa sổ không focus

import aiohttp
import pygame

ESP_URL = "ws://192.168.4.1:80/ws"

POLL_HZ = 30          # tần số đọc tay cầm
KEEPALIVE = 0.3       # gửi lại lệnh hiện tại mỗi 0.3s dù không đổi
DEADZONE = 0.30       # ngưỡng để coi cần gạt là "có hướng"


def log(*args):
    print(time.strftime("[%H:%M:%S]"), *args, flush=True)


def get_joystick():
    pygame.event.pump()
    if pygame.joystick.get_count() == 0:
        return None
    js = pygame.joystick.Joystick(0)
    return js


BUTTONS = ["A", "B", "X", "Y", "LB", "RB", "Back", "Start", "L3", "R3"]


def dz(v, d=0.12):
    return 0.0 if abs(v) < d else v


def read_command(js):
    """Đọc tay cầm, trả về dict JSON để gửi cho ESP32."""
    n = js.get_numaxes()
    lx, ly = dz(js.get_axis(0)), dz(js.get_axis(1))
    rx = dz(js.get_axis(2)) if n > 2 else 0.0
    ry = dz(js.get_axis(3)) if n > 3 else 0.0
    # Cò: -1 (thả) .. +1 (bóp hết) -> 0..1
    lt = (js.get_axis(4) + 1) / 2 if n > 4 else 0.0
    rt = (js.get_axis(5) + 1) / 2 if n > 5 else 0.0
    hat = js.get_hat(0) if js.get_numhats() > 0 else (0, 0)

    btn = [
        BUTTONS[i] if i < len(BUTTONS) else f"B{i}"
        for i in range(js.get_numbuttons())
        if js.get_button(i)
    ]

    # Lệnh rời rạc cho WifiHost.py (D-pad ưu tiên, sau đó cần trái)
    cmd = "dung"
    if hat[1] == 1:
        cmd = "len"
    elif hat[1] == -1:
        cmd = "xuong"
    elif hat[0] == -1:
        cmd = "trai"
    elif hat[0] == 1:
        cmd = "phai"
    elif max(abs(lx), abs(ly)) > DEADZONE:
        if abs(ly) >= abs(lx):
            cmd = "len" if ly < 0 else "xuong"
        else:
            cmd = "trai" if lx < 0 else "phai"

    # Nút A hoặc B = dừng khẩn cấp
    if "A" in btn or "B" in btn:
        cmd = "dung"

    return {
        "cmd": cmd,
        "lx": round(lx, 2), "ly": round(-ly, 2),
        "rx": round(rx, 2), "ry": round(-ry, 2),
        "lt": round(lt, 2), "rt": round(rt, 2),
        "dpad": list(hat),
        "btn": btn,
    }


async def receive_loop(ws):
    """In phản hồi từ ESP32."""
    async for msg in ws:
        if msg.type == aiohttp.WSMsgType.TEXT:
            log("ESP32 ->", msg.data)
        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
            break


async def send_loop(ws):
    """Đọc tay cầm và gửi JSON khi lệnh đổi (hoặc theo keepalive)."""
    last_cmd = None
    last_sent = 0.0
    js = None

    while not ws.closed:
        now = time.monotonic()

        if js is None or pygame.joystick.get_count() == 0:
            js = get_joystick()
            if js is None:
                print("\rĐang chờ tay cầm...        ", end="", flush=True)
                # mất tay cầm -> gửi dừng một lần
                if last_cmd not in (None, "dung"):
                    await ws.send_str(json.dumps({"cmd": "dung"}))
                    last_cmd = "dung"
                await asyncio.sleep(0.5)
                continue
            log("Tay cầm:", js.get_name())

        pygame.event.pump()
        data = read_command(js)

        if data["cmd"] != last_cmd or now - last_sent > KEEPALIVE:
            payload = json.dumps(data)
            await ws.send_str(payload)
            if data["cmd"] != last_cmd:
                log("GỬI ->", payload)
            last_cmd = data["cmd"]
            last_sent = now

        await asyncio.sleep(1 / POLL_HZ)


async def main():
    pygame.init()
    pygame.joystick.init()

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=5)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            try:
                log("Đang kết nối ESP32:", ESP_URL)
                async with session.ws_connect(
                    ESP_URL, heartbeat=15, max_msg_size=1024
                ) as ws:
                    log("ĐÃ KẾT NỐI ESP32")
                    tasks = [
                        asyncio.create_task(receive_loop(ws)),
                        asyncio.create_task(send_loop(ws)),
                    ]
                    done, pending = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    for t in pending:
                        t.cancel()
                    for t in done:
                        if t.exception():
                            raise t.exception()

            except Exception as e:
                log("LỖI KẾT NỐI:", repr(e))

            log("Thử lại sau 2s...")
            await asyncio.sleep(2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nBye")
    finally:
        pygame.quit()
