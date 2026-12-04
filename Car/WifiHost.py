import network
import asyncio
import json
import time
import gc
import ubinascii
from machine import Pin, time_pulse_us

try:
    import hashlib
except ImportError:
    import uhashlib as hashlib


# ==========================================
# CONFIGURATION
# ==========================================

WIFI_SSID = "ESP32-CAR"
WIFI_PASSWORD = "12345678"

SERVER_HOST = "0.0.0.0"
SERVER_PORT = 80
MAX_PAYLOAD = 1024

# Cảm biến TRƯỚC: Trig = G5, Echo = G21
FRONT_TRIG = 5
FRONT_ECHO = 21

# Cảm biến SAU: Trig = G18, Echo = G19
REAR_TRIG = 18
REAR_ECHO = 19

# L298N inputs. ENA/ENB must be enabled for the motor outputs to run.
MOTOR_IN1 = 16
MOTOR_IN2 = 17
MOTOR_IN3 = 22
MOTOR_IN4 = 23

# Đổi thành True nếu muốn bật biểu đồ trong Thonny (View -> Plotter)
BAT_BIEU_DO = False

connected_clients = 0
total_messages = 0
start_time = time.ticks_ms()

# Lưu trạng thái cảm biến mới nhất (dùng chung nếu WebSocket cần đọc)
sensor_state = {
    "front": None,
    "rear": None,
    "level": "KHOI TAO",
    "msg": "Dang khoi dong cam bien"
}

trig_f = Pin(FRONT_TRIG, Pin.OUT)
echo_f = Pin(FRONT_ECHO, Pin.IN, Pin.PULL_DOWN)
trig_r = Pin(REAR_TRIG, Pin.OUT)
echo_r = Pin(REAR_ECHO, Pin.IN, Pin.PULL_DOWN)

motor_in1 = Pin(MOTOR_IN1, Pin.OUT)
motor_in2 = Pin(MOTOR_IN2, Pin.OUT)
motor_in3 = Pin(MOTOR_IN3, Pin.OUT)
motor_in4 = Pin(MOTOR_IN4, Pin.OUT)


def set_motor_inputs(in1, in2, in3, in4):
    motor_in1.value(in1)
    motor_in2.value(in2)
    motor_in3.value(in3)
    motor_in4.value(in4)


def stop_motors():
    set_motor_inputs(0, 0, 0, 0)


stop_motors()


# ==========================================
# LOGGING
# ==========================================

def log(*args):
    if BAT_BIEU_DO:
        return  # Tắt log chữ khi vẽ Plotter để không làm nhiễu biểu đồ
    elapsed = time.ticks_diff(time.ticks_ms(), start_time) / 1000
    print("[{:7.2f}s]".format(elapsed), *args)


def free_ram():
    gc.collect()
    return gc.mem_free()


# ==========================================
# WIFI ACCESS POINT
# ==========================================

def start_wifi():
    log("STARTING WIFI")

    ap = network.WLAN(network.AP_IF)

    if ap.active():
        ap.active(False)
        time.sleep(1)

    ap.config(
        essid=WIFI_SSID,
        password=WIFI_PASSWORD,
        channel=6,
        authmode=network.AUTH_WPA2_PSK,
        hidden=False,
        max_clients=4
    )

    ap.active(True)

    for _ in range(20):
        if ap.active():
            break
        time.sleep_ms(250)

    ap.ifconfig((
        "192.168.4.1",
        "255.255.255.0",
        "192.168.4.1",
        "192.168.4.1"
    ))

    if not ap.active():
        raise RuntimeError("WiFi AP failed to start")

    log("WIFI STARTED")
    log("SSID:", WIFI_SSID)
    log("IP:", ap.ifconfig())
    log("FREE RAM:", free_ram())

    return ap


# ==========================================
# ULTRASONIC SENSORS (ASYNC - NON-BLOCKING)
# ==========================================

def doc_mot_lan(trig, echo):
    trig.value(0)
    time.sleep_us(5)
    trig.value(1)
    time.sleep_us(15)
    trig.value(0)
    # 25000 us ~ 428 cm, đủ cho tầm tối đa 400 cm và không làm lag WebSocket
    t = time_pulse_us(echo, 1, 25000)
    if t < 0:
        return None
    kc = (t * 0.0343) / 2
    return kc if 2.0 <= kc <= 400.0 else None


async def doc_loc_nhieu(trig, echo):
    mau = []
    for _ in range(3):
        kq = doc_mot_lan(trig, echo)
        if kq is not None:
            mau.append(kq)
        # Nhường CPU cho WebSocket giữa mỗi lần phát xung
        await asyncio.sleep_ms(12)
    if not mau:
        return None
    mau.sort()
    return mau[len(mau) // 2]


def danh_gia(df, dr):
    if df is None or dr is None:
        return "LOI", "Co cam bien mat xung hoac bi che sat duoi 2 cm"
    if df < 12 or dr < 12:
        if df < 12 and dr < 12:
            huong = "CA 2 DAU"
        else:
            huong = "TRUOC" if df < 12 else "SAU"
        return "NGUY HIEM", f"Vat can qua sat phia {huong} (duoi 12 cm)"
    if df < 25 or dr < 25:
        if df < 25 and dr < 25:
            huong = "CA 2 DAU"
        else:
            huong = "TRUOC" if df < 25 else "SAU"
        return "CANH BAO", f"Vat can vao vung canh bao phia {huong} (12-25 cm)"
    return "AN TOAN", "Ca 2 dau thong thoang"


async def sensor_task():
    log("SENSOR TASK STARTED (Front: G5/G21 | Rear: G18/G19)")

    while True:
        try:
            df = await doc_loc_nhieu(trig_f, echo_f)
            await asyncio.sleep_ms(20)
            dr = await doc_loc_nhieu(trig_r, echo_r)

            muc, msg = danh_gia(df, dr)
            sensor_state["front"] = round(df, 1) if df is not None else None
            sensor_state["rear"] = round(dr, 1) if dr is not None else None
            sensor_state["level"] = muc
            sensor_state["msg"] = msg

            if BAT_BIEU_DO:
                vf = min(df, 100.0) if df is not None else 0.0
                vr = min(dr, 100.0) if dr is not None else 0.0
                print(f"Truoc:{vf:.1f}, Sau:{vr:.1f}, CanhBao:25, NguyHiem:12")
            else:
                f_txt = f"{df:5.1f} cm" if df is not None else "  LOI   "
                r_txt = f"{dr:5.1f} cm" if dr is not None else "  LOI   "
                log(f"[{muc:9}] Truoc: {f_txt} | Sau: {r_txt} -- {msg}")

        except Exception as e:
            log("SENSOR ERROR:", repr(e))

        await asyncio.sleep_ms(200)


# ==========================================
# STREAM HELPERS
# ==========================================

async def read_exactly(reader, size):
    """Read exactly size bytes from the TCP stream."""
    result = bytearray()

    while len(result) < size:
        chunk = await reader.read(size - len(result))

        if not chunk:
            raise OSError("Client disconnected")

        result.extend(chunk)

    return bytes(result)


async def send_frame(writer, payload, opcode=0x1):
    """Send an unmasked WebSocket frame from server to client."""
    if isinstance(payload, str):
        payload = payload.encode()

    length = len(payload)

    header = bytearray()
    header.append(0x80 | opcode)

    if length < 126:
        header.append(length)
    elif length <= 65535:
        header.append(126)
        header.append((length >> 8) & 0xFF)
        header.append(length & 0xFF)
    else:
        header.append(127)
        for shift in range(56, -1, -8):
            header.append((length >> shift) & 0xFF)

    writer.write(header)
    writer.write(payload)
    await writer.drain()


async def send_json(writer, data):
    await send_frame(writer, json.dumps(data))


# ==========================================
# WEBSOCKET HANDSHAKE
# ==========================================

async def websocket_handshake(reader, writer):
    request_line = await reader.readline()

    if not request_line:
        return False

    log("HTTP:", request_line.decode().strip())

    websocket_key = None
    websocket_upgrade = False

    for _ in range(30):
        line = await reader.readline()

        if not line:
            return False

        if line in (b"\r\n", b"\n"):
            break

        try:
            text = line.decode().strip()
            name, value = text.split(":", 1)

            name = name.strip().lower()
            value = value.strip()

            if name == "sec-websocket-key":
                websocket_key = value
            elif name == "upgrade":
                websocket_upgrade = value.lower() == "websocket"

        except Exception:
            pass

    if not websocket_key or not websocket_upgrade:
        writer.write(
            b"HTTP/1.1 400 Bad Request\r\n"
            b"Content-Length: 0\r\n"
            b"Connection: close\r\n\r\n"
        )
        await writer.drain()
        return False

    magic = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    accept_source = (websocket_key + magic).encode()
    digest = hashlib.sha1(accept_source).digest()
    accept_key = ubinascii.b2a_base64(digest).strip()

    response = (
        b"HTTP/1.1 101 Switching Protocols\r\n"
        b"Upgrade: websocket\r\n"
        b"Connection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: " + accept_key + b"\r\n"
        b"\r\n"
    )

    writer.write(response)
    await writer.drain()

    log("WEBSOCKET HANDSHAKE OK")
    return True


# ==========================================
# RECEIVE WEBSOCKET FRAME
# ==========================================

async def receive_frame(reader):
    first = await read_exactly(reader, 2)

    opcode = first[0] & 0x0F
    masked = (first[1] & 0x80) != 0
    length = first[1] & 0x7F

    if length == 126:
        extended = await read_exactly(reader, 2)
        length = (extended[0] << 8) | extended[1]
    elif length == 127:
        extended = await read_exactly(reader, 8)
        length = 0
        for byte in extended:
            length = (length << 8) | byte

    if length > MAX_PAYLOAD:
        raise ValueError("WebSocket payload too large")

    if not masked:
        raise ValueError("Client frame must be masked")

    mask = await read_exactly(reader, 4)
    payload = bytearray(await read_exactly(reader, length))

    for i in range(length):
        payload[i] ^= mask[i % 4]

    return opcode, bytes(payload)


# ==========================================
# COMMAND HANDLER
# ==========================================

MOTOR_COMMANDS = {
    "len": (0, 1, 1, 0),
    "xuong": (1, 0, 0, 1),
    "trai": (0, 1, 0, 1),
    "phai": (1, 0, 1, 0),
    "dung": (0, 0, 0, 0)
}


async def handle_command(writer, raw_message):
    global total_messages

    try:
        data = json.loads(raw_message.decode())

        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")

        command = data.get("cmd")

        # Tùy chọn: client gửi {"cmd": "sensor"} nếu muốn lấy khoảng cách qua WebSocket
        if command == "sensor":
            response = {
                "cmd": "sensor",
                "front": sensor_state["front"],
                "rear": sensor_state["rear"],
                "level": sensor_state["level"],
                "status": sensor_state["msg"]
            }
        elif command not in MOTOR_COMMANDS:
            response = {
                "status": "lenh khong hop le",
                "cmd": command
            }
        else:
            total_messages += 1
            outputs = MOTOR_COMMANDS[command]
            set_motor_inputs(outputs[0], outputs[1], outputs[2], outputs[3])
            output_state = {
                "IN1_GPIO{}".format(MOTOR_IN1): outputs[0],
                "IN2_GPIO{}".format(MOTOR_IN2): outputs[1],
                "IN3_GPIO{}".format(MOTOR_IN3): outputs[2],
                "IN4_GPIO{}".format(MOTOR_IN4): outputs[3]
            }

            response = {
                "status": "da dat muc GPIO; chua xac nhan xe da di chuyen",
                "cmd": command,
                "motor_inputs": output_state
            }
            log("MOTOR GPIO SET:", command, output_state)

        await send_json(writer, response)

    except Exception as e:
        log("COMMAND ERROR:", repr(e))
        await send_json(writer, {
            "status": "du lieu khong hop le"
        })


# ==========================================
# TCP / WEBSOCKET CLIENT
# ==========================================

async def client_handler(reader, writer):
    global connected_clients

    client_connected = False

    try:
        log("TCP CLIENT CONNECTED")

        success = await websocket_handshake(reader, writer)

        if not success:
            return

        connected_clients += 1
        client_connected = True

        log("WEBSOCKET CLIENT CONNECTED")
        log("CLIENTS:", connected_clients)

        while True:
            opcode, payload = await receive_frame(reader)

            if opcode == 0x8:
                log("CLIENT REQUESTED CLOSE")
                await send_frame(writer, b"", opcode=0x8)
                break
            elif opcode == 0x9:
                await send_frame(writer, payload, opcode=0xA)
            elif opcode == 0xA:
                continue
            elif opcode == 0x1:
                await handle_command(writer, payload)
            else:
                log("UNSUPPORTED FRAME:", opcode)

    except Exception as e:
        log("CLIENT ERROR:", repr(e))

    finally:
        if client_connected:
            connected_clients -= 1
            if connected_clients == 0:
                stop_motors()

        try:
            writer.close()
        except Exception:
            pass

        log("CLIENT DISCONNECTED")
        log("CLIENTS:", connected_clients)
        gc.collect()


# ==========================================
# HEARTBEAT
# ==========================================

async def heartbeat():
    while True:
        await asyncio.sleep(10)
        gc.collect()
        ap = network.WLAN(network.AP_IF)
        log(
            "HEARTBEAT",
            "| WIFI:", ap.active(),
            "| CLIENTS:", connected_clients,
            "| MESSAGES:", total_messages,
            "| RAM:", gc.mem_free()
        )


# ==========================================
# MAIN
# ==========================================

async def main():
    start_wifi()

    log("FREE RAM BEFORE SERVER:", free_ram())
    log("STARTING ASYNCIO WEBSOCKET SERVER")

    await asyncio.start_server(
        client_handler,
        SERVER_HOST,
        SERVER_PORT,
        backlog=2
    )

    log("================================")
    log("ESP32 CAR WEBSOCKET + SENSOR")
    log("SSID:", WIFI_SSID)
    log("HTTP: http://192.168.4.1/")
    log("WEBSOCKET: ws://192.168.4.1:80/ws")
    log("================================")

    # Chạy song song 2 task nền: Heartbeat + Đọc 2 cảm biến siêu âm
    asyncio.create_task(heartbeat())
    asyncio.create_task(sensor_task())

    while True:
        await asyncio.sleep(1)


try:
    asyncio.run(main())

except KeyboardInterrupt:
    print("PROGRAM STOPPED")

except Exception as e:
    print("FATAL ERROR:", repr(e))
    try:
        import sys
        sys.print_exception(e)
    except Exception:
        pass

finally:
    print("PROGRAM EXIT")
    print("FREE RAM:", free_ram())
