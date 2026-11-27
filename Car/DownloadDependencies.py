import network, mip, time

SSID = "Khang Henry"
PASSWORD = "Khanglam"

def log(*a):
    print("[%5.1fs]" % (time.ticks_ms() / 1000), *a)

STATUS = {
    1000: "IDLE",
    1001: "DANG KET NOI",
    1010: "DA CO IP",
    201: "KHONG THAY SSID",
    202: "SAI MAT KHAU",
    203: "ASSOC FAIL",
    204: "HANDSHAKE TIMEOUT",
}

w = network.WLAN(network.STA_IF)

log("tat WiFi")
w.active(False)
time.sleep(1)
log("bat WiFi")
w.active(True)
time.sleep(1)

log("quet mang...")
try:
    for n in w.scan():
        log("  thay:", n[0].decode(), "| kenh:", n[2], "| rssi:", n[3])
except Exception as e:
    log("scan loi:", repr(e))

log("ket noi toi", SSID)
w.connect(SSID, PASSWORD)

t0 = time.time()
while not w.isconnected():
    st = w.status()
    log("cho... status =", st, STATUS.get(st, "?"))
    if time.time() - t0 > 20:
        log("TIMEOUT 20s, dung lai")
        break
    time.sleep(1)

if w.isconnected():
    log("WiFi OK:", w.ifconfig())
    log("rssi:", w.status("rssi"))
    log("cai aiohttp...")
    try:
        mip.install("aiohttp")
        log("cai aiohttp xong")
    except Exception as e:
        log("mip loi:", repr(e))
else:
    log("khong ket noi duoc WiFi")
