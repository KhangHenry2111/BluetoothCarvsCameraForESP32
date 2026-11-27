
import network
import asyncio
import json
import time
import gc
import ubinascii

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

connected_clients = 0
total_messages = 0
start_time = time.ticks_ms()


# ==========================================
# LOGGING
# ==========================================

def log(*args):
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

    # Read HTTP headers.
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

    # RFC 6455 WebSocket handshake.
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

COMMAND_MESSAGES = {
    "len": "da len",
    "xuong": "da xuong",
    "trai": "da quay trai",
    "phai": "da quay phai",
    "dung": "da dung"
}


async def handle_command(writer, raw_message):
    global total_messages

    try:
        data = json.loads(raw_message.decode())

        if not isinstance(data, dict):
            raise ValueError("JSON must be an object")

        command = data.get("cmd")

        if command not in COMMAND_MESSAGES:
            response = {
                "status": "lenh khong hop le",
                "cmd": command
            }
        else:
            total_messages += 1

            response = {
                "status": COMMAND_MESSAGES[command],
                "cmd": command
            }

            log("COMMAND:", command)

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

            # Connection close.
            if opcode == 0x8:
                log("CLIENT REQUESTED CLOSE")
                await send_frame(writer, b"", opcode=0x8)
                break

            # Ping -> Pong.
            elif opcode == 0x9:
                await send_frame(writer, payload, opcode=0xA)

            # Pong.
            elif opcode == 0xA:
                continue

            # Text message.
            elif opcode == 0x1:
                await handle_command(writer, payload)

            # Binary / unsupported / fragmented frames.
            else:
                log("UNSUPPORTED FRAME:", opcode)

    except Exception as e:
        log("CLIENT ERROR:", repr(e))

    finally:
        if client_connected:
            connected_clients -= 1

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
    ap = start_wifi()

    log("FREE RAM BEFORE SERVER:", free_ram())
    log("STARTING ASYNCIO WEBSOCKET SERVER")

    server = await asyncio.start_server(
        client_handler,
        SERVER_HOST,
        SERVER_PORT,
        backlog=2
    )

    log("================================")
    log("ESP32 CAR WEBSOCKET SERVER")
    log("SSID:", WIFI_SSID)
    log("HTTP: http://192.168.4.1/")
    log("WEBSOCKET: ws://192.168.4.1:80/ws")
    log("================================")

    asyncio.create_task(heartbeat())

    # Keep the server alive.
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

