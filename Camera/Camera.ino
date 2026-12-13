#include "esp_camera.h"
#include <WiFi.h>
#include "esp_http_server.h"
#include <lwip/sockets.h>
#include <esp_heap_caps.h>

// ====== CAU HINH WI-FI AP DUY NHAT CHO CA HE THONG ======
const char* WIFI_SSID = "ESP32-CAR";
const char* WIFI_PASS = "12345678";

IPAddress local_IP(192, 168, 4, 10);
IPAddress gateway(192, 168, 4, 10);
IPAddress subnet(255, 255, 255, 0);

// ====== CAU HINH RING BUFFER SIEU NHE TREN PSRAM ======
#define ENABLE_OFFLINE_CAPTURE  1                 // 1 = Bat tu chup khi mat Wi-Fi
#define OFFLINE_PSRAM_SLOTS     600               // 600 anh @ 0.5 FPS = 20 phut mat song lien tuc
#define OFFLINE_FALLBACK_SLOTS  16                // Du phong neu quen bat OPI PSRAM
#define OFFLINE_MAX_BYTES       (3 * 1024 * 1024) // Tran bo nho 3 MB PSRAM cho ring buffer
#define OFFLINE_IDLE_MS         3000              // Mat tin hieu PC/UI qua 3s moi bat dau ghi dem
#define OFFLINE_INTERVAL_MS     2000              // 0.5 FPS (2 giay / 1 anh -> cuc nhe, mat mach)
#define OFFLINE_FRAMESIZE       FRAMESIZE_96X96   // Nho nhat (96x96). Doi thanh FRAMESIZE_QQVGA (160x120) neu muon ro hon
#define OFFLINE_QUALITY         52                // Nen JPEG cuc manh (10..63, so cang lon anh cang nho, ~1.5-3 KB/anh)
#define DEFAULT_QUALITY         20                // Chat luong mac dinh khi xem Live

// ====== SO DO CHAN CHUAN ESP32-S3-WROOM N16R8 ======
#define PWDN_GPIO_NUM     -1
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM     15
#define SIOD_GPIO_NUM      4
#define SIOC_GPIO_NUM      5

#define Y9_GPIO_NUM       16
#define Y8_GPIO_NUM       17
#define Y7_GPIO_NUM       18
#define Y6_GPIO_NUM       12
#define Y5_GPIO_NUM       10
#define Y4_GPIO_NUM        8
#define Y3_GPIO_NUM        9
#define Y2_GPIO_NUM       11
#define VSYNC_GPIO_NUM     6
#define HREF_GPIO_NUM      7
#define PCLK_GPIO_NUM     13

#define LED_STATUS_PIN     2
#define LED_ACTIVE_LOW     0

static httpd_handle_t http_server = NULL;
static bool server_started = false;
static SemaphoreHandle_t cam_mutex = NULL;

static float current_fps = 0.0f;
static uint32_t fps_frames = 0;
static uint32_t fps_last_ts = 0;
static size_t last_jpg_kb = 0;
static int current_quality = DEFAULT_QUALITY;
static framesize_t user_framesize = FRAMESIZE_QVGA;
static char sensor_name[24] = "Unknown";
static char cam_mode_str[24] = "--";

static volatile bool had_ui_client = false;
static volatile uint32_t last_ui_seen_ms = 0;
static volatile bool in_offline_mode = false;
static uint32_t last_offline_cap_ms = 0;

static uint64_t synced_epoch_base = 0;
static uint32_t synced_millis_base = 0;

struct OfflineFrame {
  uint32_t id;
  uint32_t uptime_ms;
  uint64_t epoch_sec;
  uint8_t* data;
  size_t len;
  bool valid;
};

static OfflineFrame* offline_buf = NULL;
static int offline_max_slots = 0;
static int offline_write_idx = 0;
static int offline_count = 0;
static size_t offline_bytes_used = 0;
static uint32_t next_offline_id = 1;

static void setStatusLed(bool on) {
#if LED_ACTIVE_LOW
  digitalWrite(LED_STATUS_PIN, on ? LOW : HIGH);
#else
  digitalWrite(LED_STATUS_PIN, on ? HIGH : LOW);
#endif
}

static uint64_t getCurrentEpoch() {
  if (synced_epoch_base == 0) return 0;
  return synced_epoch_base + (uint64_t)((millis() - synced_millis_base) / 1000UL);
}

static const char* get_res_name(sensor_t *s) {
  if (!s) return "QVGA";
  switch (s->status.framesize) {
    case FRAMESIZE_96X96: return "96x96";
    case FRAMESIZE_QQVGA: return "QQVGA";
    case FRAMESIZE_VGA:   return "VGA";
    case FRAMESIZE_SVGA:  return "SVGA";
    default:              return "QVGA";
  }
}

// ==========================================
// QUAN LY RING BUFFER TREN PSRAM (FIFO)
// ==========================================
static void initOfflineRing() {
  if (psramFound()) {
    offline_max_slots = OFFLINE_PSRAM_SLOTS;
    offline_buf = (OfflineFrame*)heap_caps_calloc(offline_max_slots, sizeof(OfflineFrame), MALLOC_CAP_SPIRAM);
    Serial.printf("[PSRAM RING] OK! Free PSRAM: %u KB | Max: %d anh / %u KB\n",
                  (unsigned)(ESP.getFreePsram() / 1024),
                  offline_max_slots,
                  (unsigned)(OFFLINE_MAX_BYTES / 1024));
  } else {
    offline_max_slots = OFFLINE_FALLBACK_SLOTS;
    offline_buf = (OfflineFrame*)calloc(offline_max_slots, sizeof(OfflineFrame));
    Serial.println("[WARN] Chua bat OPI PSRAM! Chi dung tam 16 slot RAM thuong.");
  }
}

static void removeSlotByIndexLocked(int idx) {
  if (!offline_buf || idx < 0 || idx >= offline_max_slots) return;
  if (offline_buf[idx].valid) {
    if (offline_buf[idx].data) {
      free(offline_buf[idx].data);
      offline_buf[idx].data = NULL;
    }
    if (offline_bytes_used >= offline_buf[idx].len) {
      offline_bytes_used -= offline_buf[idx].len;
    } else {
      offline_bytes_used = 0;
    }
    offline_buf[idx].len = 0;
    offline_buf[idx].valid = false;
    if (offline_count > 0) offline_count--;
  }
}

static void clearOfflineBufferLocked() {
  if (!offline_buf) return;
  for (int i = 0; i < offline_max_slots; i++) {
    removeSlotByIndexLocked(i);
  }
  offline_write_idx = 0;
  offline_count = 0;
  offline_bytes_used = 0;
}

static int findSlotByIdLocked(uint32_t id) {
  if (!offline_buf) return -1;
  for (int i = 0; i < offline_max_slots; i++) {
    if (offline_buf[i].valid && offline_buf[i].id == id) return i;
  }
  return -1;
}

static int findOldestValidIndexLocked() {
  if (!offline_buf || offline_count <= 0) return -1;
  for (int step = 0; step < offline_max_slots; step++) {
    int idx = (offline_write_idx + step) % offline_max_slots;
    if (offline_buf[idx].valid) return idx;
  }
  return -1;
}

static void flushDummyFramesLocked(int count) {
  for (int i = 0; i < count; i++) {
    camera_fb_t *dump = esp_camera_fb_get();
    if (dump) esp_camera_fb_return(dump);
    delay(25);
  }
}

static void restoreUserCamSettingsLocked() {
  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    s->set_framesize(s, user_framesize);
    s->set_quality(s, current_quality);
  }
  in_offline_mode = false;
  flushDummyFramesLocked(1);
}

static void captureOfflineFrame() {
  if (!offline_buf || offline_max_slots <= 0 || !cam_mutex) return;
  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(200)) != pdTRUE) return;

  if (!in_offline_mode) {
    sensor_t *s = esp_camera_sensor_get();
    if (s) {
      s->set_framesize(s, OFFLINE_FRAMESIZE);
      s->set_quality(s, OFFLINE_QUALITY);
    }
    in_offline_mode = true;
    // Xa 2 frame cu trong DMA buffer de tranh luu nham anh QVGA lon vao slot dau
    flushDummyFramesLocked(2);
  }

  camera_fb_t *fb = esp_camera_fb_get();
  if (fb && fb->len > 100) {
    // Neu o ghi hien tai dang chua anh cu -> xoa de ghi de (vong tron)
    if (offline_buf[offline_write_idx].valid) {
      removeSlotByIndexLocked(offline_write_idx);
    }

    // Giu tong dung luong Ring Buffer luon <= OFFLINE_MAX_BYTES
    while (offline_bytes_used + fb->len > OFFLINE_MAX_BYTES) {
      int oldest = findOldestValidIndexLocked();
      if (oldest < 0) break;
      removeSlotByIndexLocked(oldest);
    }

    uint8_t *copy = NULL;
    for (int attempt = 0; attempt < 5; attempt++) {
      copy = psramFound()
          ? (uint8_t*)heap_caps_malloc(fb->len, MALLOC_CAP_SPIRAM)
          : (uint8_t*)malloc(fb->len);
      if (copy) break;
      int oldest = findOldestValidIndexLocked();
      if (oldest < 0) break;
      removeSlotByIndexLocked(oldest);
    }

    if (copy) {
      memcpy(copy, fb->buf, fb->len);
      offline_buf[offline_write_idx].id = next_offline_id++;
      offline_buf[offline_write_idx].uptime_ms = millis();
      offline_buf[offline_write_idx].epoch_sec = getCurrentEpoch();
      offline_buf[offline_write_idx].data = copy;
      offline_buf[offline_write_idx].len = fb->len;
      offline_buf[offline_write_idx].valid = true;

      offline_write_idx = (offline_write_idx + 1) % offline_max_slots;
      offline_count++;
      offline_bytes_used += fb->len;

      Serial.printf("[RING REC] #%u (%u B) | Dem: %d/%d (%u KB) | Free PSRAM: %u KB\n",
                    (unsigned)(next_offline_id - 1),
                    (unsigned)fb->len,
                    offline_count,
                    offline_max_slots,
                    (unsigned)((offline_bytes_used + 512) / 1024),
                    (unsigned)(ESP.getFreePsram() / 1024));
    } else {
      Serial.println("[RING REC] Khong du RAM cap phat!");
    }
    esp_camera_fb_return(fb);
  } else if (fb) {
    esp_camera_fb_return(fb);
  }

  xSemaphoreGive(cam_mutex);
}

static void applyCameraCommandLocked(const char* cmd) {
  if (!cmd || !cmd[0]) return;

  if (strncmp(cmd, "sync:", 5) == 0) {
    uint64_t ep = strtoull(cmd + 5, NULL, 10);
    if (ep > 1700000000ULL) {
      synced_epoch_base = ep;
      synced_millis_base = millis();
      Serial.printf("[TIME] Dong bo moc gio Unix: %llu\n", (unsigned long long)ep);
    }
    return;
  }

  sensor_t *s = esp_camera_sensor_get();
  if (!s) return;

  if (strcmp(cmd, "96x96") == 0) {
    user_framesize = FRAMESIZE_96X96;
    s->set_framesize(s, user_framesize);
  } else if (strcmp(cmd, "qqvga") == 0) {
    user_framesize = FRAMESIZE_QQVGA;
    s->set_framesize(s, user_framesize);
  } else if (strcmp(cmd, "qvga") == 0) {
    user_framesize = FRAMESIZE_QVGA;
    s->set_framesize(s, user_framesize);
  } else if (strcmp(cmd, "vga") == 0) {
    user_framesize = FRAMESIZE_VGA;
    s->set_framesize(s, user_framesize);
  } else if (strcmp(cmd, "svga") == 0 && psramFound()) {
    user_framesize = FRAMESIZE_SVGA;
    s->set_framesize(s, user_framesize);
  } else if (strcmp(cmd, "vflip") == 0) {
    s->set_vflip(s, !s->status.vflip);
  } else if (strcmp(cmd, "hmirror") == 0) {
    s->set_hmirror(s, !s->status.hmirror);
  } else if (strncmp(cmd, "q:", 2) == 0) {
    int q = atoi(cmd + 2);
    if (q >= 10 && q <= 63) {
      s->set_quality(s, q);
      current_quality = q;
    }
  }
}

// ==========================================
// TRANG WEB TRUC TIEP TAI http://192.168.4.10/
// ==========================================
static const char INDEX_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>ESP32-S3-CAM AP + PSRAM Ring</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 16px; background: #090d16; color: #e2e8f0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      display: flex; justify-content: center;
    }
    .app { width: 100%; max-width: 780px; }
    .header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    .title { font-size: 20px; font-weight: 700; color: #38bdf8; margin: 0; }
    .badge { background: #11263a; color: #38bdf8; border: 1px solid #1e4976; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; }
    .grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 12px; }
    .card { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 10px 12px; }
    .label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.4px; color: #94a3b8; }
    .val { font-size: 18px; font-weight: 700; color: #f8fafc; margin-top: 4px; }
    .sub { font-size: 11px; color: #64748b; margin-top: 2px; }
    .stage {
      position: relative; background: #000; border: 1px solid #1f2937; border-radius: 14px;
      overflow: hidden; min-height: 260px; display: flex; align-items: center; justify-content: center;
    }
    #view { width: 100%; max-height: 460px; object-fit: contain; display: block; }
    .controls { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 12px; margin-top: 12px; }
    .row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; align-items: center; }
    .row:last-child { margin-bottom: 0; }
    button {
      flex: 1 1 90px; padding: 10px 10px; border-radius: 9px; border: 1px solid #2b384e;
      background: #1a2436; color: #f1f5f9; font-size: 13px; font-weight: 600; cursor: pointer;
    }
    button:hover { background: #24334d; }
    button.active { background: #0284c7; border-color: #38bdf8; color: #fff; }
    .slider-wrap { display: flex; align-items: center; gap: 10px; width: 100%; font-size: 13px; color: #cbd5e1; }
    input[type="range"] { flex: 1; accent-color: #38bdf8; }
    .footer-info { margin-top: 10px; font-size: 12px; color: #64748b; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
    @media (max-width: 600px) { .grid { grid-template-columns: repeat(2, 1fr); } }
  </style>
</head>
<body>
  <div class="app">
    <div class="header">
      <h1 class="title">ESP32-S3-CAM (AP + PSRAM Ring)</h1>
      <span class="badge" id="ipBadge">192.168.4.10 (AP)</span>
    </div>

    <div class="grid">
      <div class="card">
        <div class="label">FPS (Cam / Web)</div>
        <div class="val" id="fps">0.0 / 0</div>
        <div class="sub" id="resLabel">Frame: QVGA</div>
      </div>
      <div class="card">
        <div class="label">Dung Luong Anh</div>
        <div class="val" id="kb">0 KB</div>
        <div class="sub" id="qSub">JPEG Quality: 20</div>
      </div>
      <div class="card">
        <div class="label">Thiet Bi Noi AP</div>
        <div class="val" id="clients">0 may</div>
        <div class="sub" id="uptime">Uptime: 0s</div>
      </div>
      <div class="card">
        <div class="label">Cam Bien</div>
        <div class="val" id="sensor">--</div>
        <div class="sub" id="modeSub">--</div>
      </div>
      <div class="card">
        <div class="label">PSRAM / Ring Buf</div>
        <div class="val" id="psram">--</div>
        <div class="sub" id="offlineSub">Ring: 0 anh (0 KB)</div>
      </div>
      <div class="card">
        <div class="label">Trang Thai WS</div>
        <div class="val" id="stState">Dang noi...</div>
        <div class="sub">/ws (Port 80)</div>
      </div>
    </div>

    <div class="stage">
      <canvas id="view" width="320" height="240"></canvas>
    </div>

    <div class="controls">
      <div class="row">
        <button id="btn_96x96" onclick="sendCmd('96x96')">96x96</button>
        <button id="btn_qqvga" onclick="sendCmd('qqvga')">QQVGA</button>
        <button id="btn_qvga" class="active" onclick="sendCmd('qvga')">QVGA</button>
        <button id="btn_vga" onclick="sendCmd('vga')">VGA</button>
        <button id="btn_svga" onclick="sendCmd('svga')">SVGA</button>
      </div>
      <div class="row">
        <div class="slider-wrap">
          <span>Nen JPEG (so lon = anh nho nhat):</span>
          <input id="qSlider" type="range" min="10" max="63" value="20" oninput="onQuality(this.value)">
          <b id="qVal">20</b>
        </div>
      </div>
      <div class="row">
        <button onclick="sendCmd('vflip')">Lat Doc</button>
        <button onclick="sendCmd('hmirror')">Lat Ngang</button>
        <button onclick="syncOffline()">Tai &amp; Xoa Ring</button>
        <button onclick="saveSnapshot()">Luu 1 Anh</button>
      </div>
    </div>

    <div class="footer-info">
      <span>WebSocket: <b id="surlText"></b></span>
      <span id="lastAction">San sang</span>
    </div>
  </div>

  <script>
    const wsUrl = 'ws://' + location.hostname + '/ws';
    document.getElementById('surlText').textContent = wsUrl;
    document.getElementById('ipBadge').textContent = location.hostname + ' (AP)';

    const canvas = document.getElementById('view');
    const ctx = canvas.getContext('2d', { alpha: false });
    let ws = null;
    let reconnectTimer = null;
    let webFrames = 0, webFps = 0, camFps = 0, lastFrameTime = 0;

    function requestFrame() { if (ws && ws.readyState === WebSocket.OPEN) ws.send('f'); }
    function requestTelemetry() { if (ws && ws.readyState === WebSocket.OPEN) ws.send('t'); }

    setInterval(() => {
      webFps = webFrames; webFrames = 0;
      document.getElementById('fps').textContent = camFps.toFixed(1) + ' / ' + webFps;
      if (ws && ws.readyState === WebSocket.OPEN) {
        requestTelemetry();
        if (Date.now() - lastFrameTime > 2500) requestFrame();
      }
    }, 1000);

    function formatUptime(sec) {
      const m = Math.floor(sec / 60), s = sec % 60;
      return m > 0 ? `Uptime: ${m}m ${s}s` : `Uptime: ${s}s`;
    }

    function connectWS() {
      if (ws) { try { ws.onclose = null; ws.close(); } catch (_) {} }
      document.getElementById('stState').textContent = 'Dang noi...';
      ws = new WebSocket(wsUrl);
      ws.binaryType = 'blob';

      ws.onopen = () => {
        document.getElementById('stState').textContent = 'Dang phat';
        lastFrameTime = Date.now();
        ws.send('sync:' + Math.floor(Date.now() / 1000));
        requestTelemetry();
        requestFrame();
      };
      ws.onclose = () => {
        document.getElementById('stState').textContent = 'Mat ket noi';
        if (reconnectTimer) clearTimeout(reconnectTimer);
        reconnectTimer = setTimeout(connectWS, 1200);
      };
      ws.onerror = () => { try { ws.close(); } catch (_) {} };

      ws.onmessage = (ev) => {
        if (typeof ev.data === 'string') {
          try {
            const d = JSON.parse(ev.data);
            if (d.err) { setTimeout(requestFrame, 300); return; }
            camFps = Number(d.fps || 0);
            document.getElementById('fps').textContent = camFps.toFixed(1) + ' / ' + webFps;
            document.getElementById('kb').textContent = (d.kb || 0) + ' KB';
            document.getElementById('clients').textContent = (d.clients ?? 0) + ' may';
            document.getElementById('uptime').textContent = formatUptime(d.uptime || 0);
            document.getElementById('sensor').textContent = d.sensor || '--';
            document.getElementById('modeSub').textContent = d.mode || 'DVP S3';
            document.getElementById('psram').textContent = d.psram ? ((d.free_psram_kb || 0) + ' KB') : 'KHONG';
            document.getElementById('offlineSub').textContent = 'Ring: ' + (d.offline || 0) + ' anh (' + (d.offline_kb || 0) + ' KB)';
            if (d.q) document.getElementById('qSub').textContent = 'JPEG Quality: ' + d.q;
            if (d.res) {
              document.getElementById('resLabel').textContent = 'Frame: ' + d.res.toUpperCase();
              ['96x96', 'qqvga', 'qvga', 'vga', 'svga'].forEach(k => {
                const el = document.getElementById('btn_' + k);
                if (el) el.classList.toggle('active', k === d.res.toLowerCase());
              });
            }
          } catch (_) {}
          return;
        }

        lastFrameTime = Date.now();
        document.getElementById('stState').textContent = 'Dang phat';
        if (window.createImageBitmap) {
          createImageBitmap(ev.data).then(bmp => {
            if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
              canvas.width = bmp.width; canvas.height = bmp.height;
            }
            ctx.drawImage(bmp, 0, 0);
            bmp.close();
            webFrames++;
            requestFrame();
          }).catch(() => setTimeout(requestFrame, 100));
        }
      };
    }

    function sendCmd(cmd) {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(cmd);
        document.getElementById('lastAction').textContent = 'Gui WS: ' + cmd;
      }
    }

    let qTimer = null;
    function onQuality(val) {
      document.getElementById('qVal').textContent = val;
      document.getElementById('qSub').textContent = 'JPEG Quality: ' + val;
      clearTimeout(qTimer);
      qTimer = setTimeout(() => sendCmd('q:' + val), 120);
    }

    function saveSnapshot() {
      const a = document.createElement('a');
      a.download = 'esp32_s3_cam_' + Date.now() + '.jpg';
      a.href = canvas.toDataURL('image/jpeg', 0.95);
      a.click();
    }

    async function syncOffline() {
      const r = await fetch('/offline/list');
      const d = await r.json();
      if (!d.items || !d.items.length) {
        document.getElementById('lastAction').textContent = 'Khong co anh trong Ring Buffer';
        return;
      }
      for (const item of d.items) {
        const res = await fetch('/offline/img?id=' + item.id);
        if (res.ok) {
          const blob = await res.blob();
          const a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download = 'ring_' + (item.ts || item.uptime_ms) + '_id' + item.id + '.jpg';
          a.click();
          await fetch('/offline/ack?id=' + item.id);
          await new Promise(ok => setTimeout(ok, 150));
        }
      }
      document.getElementById('lastAction').textContent = 'Da tai & xoa ' + d.items.length + ' anh';
      requestTelemetry();
    }

    connectWS();
  </script>
</body>
</html>
)rawliteral";

// ==========================================
// HTTP HANDLERS (LIVE + RING BUFFER API)
// ==========================================
static esp_err_t index_handler(httpd_req_t *req) {
  httpd_resp_set_type(req, "text/html");
  return httpd_resp_send(req, INDEX_HTML, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t capture_handler(httpd_req_t *req) {
  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(300)) != pdTRUE) {
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    xSemaphoreGive(cam_mutex);
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  esp_err_t res = httpd_resp_send(req, (const char *)fb->buf, fb->len);
  esp_camera_fb_return(fb);
  xSemaphoreGive(cam_mutex);
  return res;
}

static esp_err_t cmd_handler(httpd_req_t *req) {
  char qbuf[96] = {0}, act[48] = {0};
  if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK &&
      httpd_query_key_value(qbuf, "act", act, sizeof(act)) == ESP_OK) {
    if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(200)) == pdTRUE) {
      applyCameraCommandLocked(act);
      xSemaphoreGive(cam_mutex);
    }
  }
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, "{\"ok\":true}", HTTPD_RESP_USE_STRLEN);
}

static esp_err_t offline_list_handler(httpd_req_t *req) {
  had_ui_client = true;
  last_ui_seen_ms = millis();

  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");

  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(250)) != pdTRUE) {
    return httpd_resp_send(req, "{\"count\":0,\"free_psram_kb\":0,\"items\":[]}", HTTPD_RESP_USE_STRLEN);
  }

  char chunk[160];
  snprintf(chunk, sizeof(chunk),
           "{\"count\":%d,\"max\":%d,\"bytes_kb\":%u,\"free_psram_kb\":%u,\"items\":[",
           offline_count,
           offline_max_slots,
           (unsigned)((offline_bytes_used + 512) / 1024),
           (unsigned)(ESP.getFreePsram() / 1024));
  httpd_resp_send_chunk(req, chunk, strlen(chunk));

  bool first = true;
  for (int step = 0; step < offline_max_slots; step++) {
    int idx = (offline_write_idx + step) % offline_max_slots;
    if (offline_buf && offline_buf[idx].valid) {
      snprintf(chunk, sizeof(chunk),
               "%s{\"id\":%u,\"ts\":%llu,\"uptime_ms\":%u,\"size\":%u}",
               first ? "" : ",",
               (unsigned)offline_buf[idx].id,
               (unsigned long long)offline_buf[idx].epoch_sec,
               (unsigned)offline_buf[idx].uptime_ms,
               (unsigned)offline_buf[idx].len);
      first = false;
      httpd_resp_send_chunk(req, chunk, strlen(chunk));
    }
  }

  xSemaphoreGive(cam_mutex);
  httpd_resp_send_chunk(req, "]}", 2);
  return httpd_resp_send_chunk(req, NULL, 0);
}

static esp_err_t offline_img_handler(httpd_req_t *req) {
  char qbuf[48] = {0}, val[16] = {0};
  if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) != ESP_OK ||
      httpd_query_key_value(qbuf, "id", val, sizeof(val)) != ESP_OK) {
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }

  uint32_t target_id = strtoul(val, NULL, 10);
  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(300)) != pdTRUE) {
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }

  int idx = findSlotByIdLocked(target_id);
  if (idx < 0 || !offline_buf[idx].data) {
    xSemaphoreGive(cam_mutex);
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }

  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  esp_err_t res = httpd_resp_send(req, (const char*)offline_buf[idx].data, offline_buf[idx].len);
  xSemaphoreGive(cam_mutex);
  return res;
}

static esp_err_t offline_ack_handler(httpd_req_t *req) {
  char qbuf[48] = {0}, val[16] = {0};
  if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK &&
      httpd_query_key_value(qbuf, "id", val, sizeof(val)) == ESP_OK) {
    if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(250)) == pdTRUE) {
      if (strcmp(val, "all") == 0) {
        clearOfflineBufferLocked();
      } else {
        int idx = findSlotByIdLocked(strtoul(val, NULL, 10));
        if (idx >= 0) removeSlotByIndexLocked(idx);
      }
      xSemaphoreGive(cam_mutex);
    }
  }
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, "{\"ok\":true}", HTTPD_RESP_USE_STRLEN);
}

static esp_err_t offline_info_handler(httpd_req_t *req) {
  char json[128];
  snprintf(json, sizeof(json), "{\"count\":%d,\"max\":%d,\"bytes_kb\":%u,\"free_psram_kb\":%u}",
           offline_count,
           offline_max_slots,
           (unsigned)((offline_bytes_used + 512) / 1024),
           (unsigned)(ESP.getFreePsram() / 1024));
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, json, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t offline_get_handler(httpd_req_t *req) {
  char qbuf[32] = {0}, val[8] = {0};
  int target_pos = 0;
  if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK &&
      httpd_query_key_value(qbuf, "i", val, sizeof(val)) == ESP_OK) {
    target_pos = atoi(val);
  }
  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(300)) != pdTRUE) {
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }

  int found_idx = -1, seen = 0;
  for (int step = 0; step < offline_max_slots; step++) {
    int idx = (offline_write_idx + step) % offline_max_slots;
    if (offline_buf && offline_buf[idx].valid) {
      if (seen == target_pos) { found_idx = idx; break; }
      seen++;
    }
  }

  if (found_idx < 0 || !offline_buf[found_idx].data) {
    xSemaphoreGive(cam_mutex);
    httpd_resp_send_404(req);
    return ESP_FAIL;
  }

  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  esp_err_t res = httpd_resp_send(req, (const char*)offline_buf[found_idx].data, offline_buf[found_idx].len);
  xSemaphoreGive(cam_mutex);
  return res;
}

static esp_err_t offline_clear_handler(httpd_req_t *req) {
  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(300)) == pdTRUE) {
    clearOfflineBufferLocked();
    xSemaphoreGive(cam_mutex);
  }
  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  return httpd_resp_send(req, "{\"cleared\":true}", HTTPD_RESP_USE_STRLEN);
}

// ==========================================
// WEBSOCKET LIVE STREAM (/ws)
// ==========================================
static esp_err_t sendTelemetryWS(httpd_req_t *req) {
  sensor_t *s = esp_camera_sensor_get();
  char json[416];
  snprintf(json, sizeof(json),
           "{\"fps\":%.1f,\"kb\":%u,\"clients\":%u,\"uptime\":%u,\"sensor\":\"%s\",\"mode\":\"%s\",\"psram\":%s,\"free_psram_kb\":%u,\"heap_kb\":%u,\"res\":\"%s\",\"q\":%d,\"offline\":%d,\"offline_kb\":%u}",
           current_fps,
           (unsigned)last_jpg_kb,
           (unsigned)WiFi.softAPgetStationNum(),
           (unsigned)(millis() / 1000),
           sensor_name,
           cam_mode_str,
           psramFound() ? "true" : "false",
           (unsigned)(ESP.getFreePsram() / 1024),
           (unsigned)(ESP.getFreeHeap() / 1024),
           get_res_name(s),
           current_quality,
           offline_count,
           (unsigned)((offline_bytes_used + 512) / 1024));

  httpd_ws_frame_t pkt = {};
  pkt.type    = HTTPD_WS_TYPE_TEXT;
  pkt.payload = (uint8_t*)json;
  pkt.len     = strlen(json);
  pkt.final   = true;
  return httpd_ws_send_frame(req, &pkt);
}

static esp_err_t ws_handler(httpd_req_t *req) {
  had_ui_client = true;
  last_ui_seen_ms = millis();

  if (req->method == HTTP_GET) {
    int fd = httpd_req_to_sockfd(req);
#ifdef TCP_NODELAY
    int flag = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &flag, sizeof(flag));
#endif
    if (in_offline_mode && xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(200)) == pdTRUE) {
      restoreUserCamSettingsLocked();
      xSemaphoreGive(cam_mutex);
    }
    Serial.printf("[WS] Client da ket noi (fd=%d)\n", fd);
    return ESP_OK;
  }

  httpd_ws_frame_t ws_pkt = {};
  ws_pkt.type = HTTPD_WS_TYPE_TEXT;
  esp_err_t ret = httpd_ws_recv_frame(req, &ws_pkt, 0);
  if (ret != ESP_OK) return ret;

  if (ws_pkt.type == HTTPD_WS_TYPE_CLOSE) {
    current_fps = 0.0f;
    return ESP_OK;
  }
  if (ws_pkt.len == 0 || ws_pkt.len >= 96) return ESP_OK;

  uint8_t buf[96] = {0};
  ws_pkt.payload = buf;
  ret = httpd_ws_recv_frame(req, &ws_pkt, ws_pkt.len);
  if (ret != ESP_OK) return ret;

  const char* cmd = (const char*)buf;

  if (strcmp(cmd, "f") == 0) {
    if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(250)) != pdTRUE) return ESP_OK;
    if (in_offline_mode) restoreUserCamSettingsLocked();

    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) {
      xSemaphoreGive(cam_mutex);
      const char* errJson = "{\"err\":\"fb_null\"}";
      httpd_ws_frame_t err_pkt = {};
      err_pkt.type = HTTPD_WS_TYPE_TEXT;
      err_pkt.payload = (uint8_t*)errJson;
      err_pkt.len = strlen(errJson);
      err_pkt.final = true;
      return httpd_ws_send_frame(req, &err_pkt);
    }

    last_jpg_kb = (fb->len + 512) / 1024;
    httpd_ws_frame_t bin_pkt = {};
    bin_pkt.type    = HTTPD_WS_TYPE_BINARY;
    bin_pkt.payload = fb->buf;
    bin_pkt.len     = fb->len;
    bin_pkt.final   = true;

    esp_err_t res = httpd_ws_send_frame(req, &bin_pkt);
    esp_camera_fb_return(fb);
    xSemaphoreGive(cam_mutex);

    if (res == ESP_OK) {
      fps_frames++;
      uint32_t now = millis();
      if (fps_last_ts == 0) fps_last_ts = now;
      if (now - fps_last_ts >= 1000) {
        current_fps = fps_frames * 1000.0f / (now - fps_last_ts);
        fps_frames = 0;
        fps_last_ts = now;
      }
    }
    return res;
  }

  if (strcmp(cmd, "t") == 0) return sendTelemetryWS(req);

  if (xSemaphoreTake(cam_mutex, pdMS_TO_TICKS(250)) == pdTRUE) {
    applyCameraCommandLocked(cmd);
    xSemaphoreGive(cam_mutex);
  }
  return sendTelemetryWS(req);
}

void startServers() {
  if (server_started) return;

  httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
  cfg.server_port = 80;
  cfg.max_open_sockets = 6;
  cfg.max_uri_handlers = 12;
  cfg.lru_purge_enable = true;
  cfg.stack_size = 6144;

  if (httpd_start(&http_server, &cfg) == ESP_OK) {
    httpd_uri_t u_idx  = {"/", HTTP_GET, index_handler, NULL, false, false, NULL};
    httpd_uri_t u_cap  = {"/capture", HTTP_GET, capture_handler, NULL, false, false, NULL};
    httpd_uri_t u_ws   = {"/ws", HTTP_GET, ws_handler, NULL, true, false, NULL};
    httpd_uri_t u_cmd  = {"/cmd", HTTP_GET, cmd_handler, NULL, false, false, NULL};
    httpd_uri_t u_ol   = {"/offline/list", HTTP_GET, offline_list_handler, NULL, false, false, NULL};
    httpd_uri_t u_oimg = {"/offline/img", HTTP_GET, offline_img_handler, NULL, false, false, NULL};
    httpd_uri_t u_oack = {"/offline/ack", HTTP_GET, offline_ack_handler, NULL, false, false, NULL};
    httpd_uri_t u_oi   = {"/offline/info", HTTP_GET, offline_info_handler, NULL, false, false, NULL};
    httpd_uri_t u_og   = {"/offline/get", HTTP_GET, offline_get_handler, NULL, false, false, NULL};
    httpd_uri_t u_oc   = {"/offline/clear", HTTP_GET, offline_clear_handler, NULL, false, false, NULL};

    httpd_register_uri_handler(http_server, &u_idx);
    httpd_register_uri_handler(http_server, &u_cap);
    httpd_register_uri_handler(http_server, &u_ws);
    httpd_register_uri_handler(http_server, &u_cmd);
    httpd_register_uri_handler(http_server, &u_ol);
    httpd_register_uri_handler(http_server, &u_oimg);
    httpd_register_uri_handler(http_server, &u_oack);
    httpd_register_uri_handler(http_server, &u_oi);
    httpd_register_uri_handler(http_server, &u_og);
    httpd_register_uri_handler(http_server, &u_oc);

    server_started = true;
    Serial.println("[HTTP+WS] San sang tai http://192.168.4.10/ va ws://192.168.4.10/ws");
  }
}

bool tryInitCamera(int xclk_hz, int fb_count, camera_grab_mode_t grab_mode) {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer   = LEDC_TIMER_0;
  config.pin_d0       = Y2_GPIO_NUM;
  config.pin_d1       = Y3_GPIO_NUM;
  config.pin_d2       = Y4_GPIO_NUM;
  config.pin_d3       = Y5_GPIO_NUM;
  config.pin_d4       = Y6_GPIO_NUM;
  config.pin_d5       = Y7_GPIO_NUM;
  config.pin_d6       = Y8_GPIO_NUM;
  config.pin_d7       = Y9_GPIO_NUM;
  config.pin_xclk     = XCLK_GPIO_NUM;
  config.pin_pclk     = PCLK_GPIO_NUM;
  config.pin_vsync    = VSYNC_GPIO_NUM;
  config.pin_href     = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn     = PWDN_GPIO_NUM;
  config.pin_reset    = RESET_GPIO_NUM;
  config.xclk_freq_hz = xclk_hz;
  config.pixel_format = PIXFORMAT_JPEG;
  config.fb_location  = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  config.frame_size   = psramFound() ? FRAMESIZE_SVGA : FRAMESIZE_QVGA;
  config.jpeg_quality = DEFAULT_QUALITY;
  config.fb_count     = fb_count;
  config.grab_mode    = grab_mode;

  if (esp_camera_init(&config) != ESP_OK) return false;

  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    if (s->id.PID == OV2640_PID) {
      strcpy(sensor_name, "OV2640");
    } else if (s->id.PID == OV3660_PID) {
      strcpy(sensor_name, "OV3660");
      s->set_vflip(s, 1);
      s->set_brightness(s, 1);
      s->set_saturation(s, -2);
      s->set_bpc(s, 1);
      s->set_wpc(s, 1);
    } else {
      snprintf(sensor_name, sizeof(sensor_name), "0x%X", s->id.PID);
    }
    s->set_framesize(s, user_framesize);
    s->set_quality(s, DEFAULT_QUALITY);
  }

  int ok = 0;
  for (int i = 0; i < 2; i++) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) {
      if (fb->len > 100) ok++;
      esp_camera_fb_return(fb);
    }
    delay(60);
  }
  if (ok == 0) {
    esp_camera_deinit();
    delay(100);
    return false;
  }

  snprintf(cam_mode_str, sizeof(cam_mode_str), "%dMHz | %d-Buf", xclk_hz / 1000000, fb_count);
  Serial.printf("[CAM] OK! %s | %s\n", sensor_name, cam_mode_str);
  return true;
}

bool startCarAP() {
  WiFi.persistent(false);
  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);
  WiFi.setTxPower(WIFI_POWER_17dBm);
  WiFi.softAPConfig(local_IP, gateway, subnet);

  if (WiFi.softAP(WIFI_SSID, WIFI_PASS, 6, 0, 4)) {
    setStatusLed(true);
    Serial.printf("[AP] Phat Wi-Fi '%s' thanh cong! IP: %s\n",
                  WIFI_SSID, WiFi.softAPIP().toString().c_str());
    return true;
  }
  setStatusLed(false);
  Serial.println("[AP] Loi phat Wi-Fi AP!");
  return false;
}

void setup() {
  pinMode(LED_STATUS_PIN, OUTPUT);
  setStatusLed(false);
  cam_mutex = xSemaphoreCreateMutex();

  delay(1000);
  Serial.begin(115200);
  Serial.println("\n=== ESP32-S3-CAM AP + LOW-RES PSRAM RING ===");

  initOfflineRing();

  bool camOK = psramFound() && tryInitCamera(12000000, 2, CAMERA_GRAB_LATEST);
  if (!camOK) camOK = tryInitCamera(10000000, 1, CAMERA_GRAB_WHEN_EMPTY);
  if (!camOK) {
    Serial.println("[LOI CAM] Khong khoi tao duoc camera!");
    while (true) {
      setStatusLed(true); delay(200);
      setStatusLed(false); delay(200);
    }
  }

  if (startCarAP()) startServers();
}

void loop() {
#if ENABLE_OFFLINE_CAPTURE
  uint32_t now = millis();
  if (had_ui_client && (now - last_ui_seen_ms > OFFLINE_IDLE_MS)) {
    if (now - last_offline_cap_ms >= OFFLINE_INTERVAL_MS) {
      last_offline_cap_ms = now;
      captureOfflineFrame();
    }
  }
#endif
  delay(50);
}