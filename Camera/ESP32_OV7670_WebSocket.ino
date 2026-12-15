
#include "esp_camera.h"
#include <WiFi.h>
#include <WebServer.h>
#include <WebSocketsServer.h>

// =====================================
// WIFI ACCESS POINT
// =====================================
const char* ssid = "ESP32_CAMERA";
const char* password = "12345678";

WebServer server(80);
WebSocketsServer webSocket(81);

// =====================================
// OV7670 GPIO - GIU NGUYEN CHAN DA DAU
// =====================================
#define PIN_XCLK   16
#define PIN_SIOD   22
#define PIN_SIOC   21

#define PIN_VSYNC  34
#define PIN_HREF   35
#define PIN_PCLK   17

#define PIN_D0     33
#define PIN_D1     25
#define PIN_D2     26
#define PIN_D3     27
#define PIN_D4     14
#define PIN_D5     13
#define PIN_D6     23
#define PIN_D7     18

#define PIN_PWDN   -1
#define PIN_RESET  32

// =====================================
// IMAGE SETTINGS
// =====================================
#define CAM_WIDTH   160
#define CAM_HEIGHT  120
#define FRAME_SIZE  (CAM_WIDTH * CAM_HEIGHT * 2)
#define CHUNK_SIZE  8192

bool cameraReady = false;

// =====================================
// WEB PAGE
// =====================================
const char webpage[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">

<title>ESP32 OV7670 CAMERA</title>

<style>
body {
  background: #101820;
  color: white;
  font-family: Arial;
  text-align: center;
  margin: 0;
  padding: 20px;
}

h2 {
  color: #00e6a0;
}

.container {
  max-width: 650px;
  margin: auto;
  background: #1c2935;
  padding: 20px;
  border-radius: 15px;
}

canvas {
  width: 100%;
  max-width: 480px;
  background: black;
  border: 2px solid #00e6a0;
  image-rendering: pixelated;
}

#status {
  color: #00e6a0;
  margin: 15px;
}

button {
  background: #00a878;
  color: white;
  border: none;
  padding: 12px 25px;
  border-radius: 8px;
  cursor: pointer;
}
</style>
</head>

<body>

<div class="container">

<h2>ESP32 OV7670 CAMERA</h2>

<p id="status">Dang ket noi...</p>

<canvas id="screen"
width="160"
height="120"></canvas>

<p id="fps">FPS: 0</p>

<button onclick="connectCamera()">Ket noi lai</button>

</div>

<script>

const WIDTH = 160;
const HEIGHT = 120;
const FRAME_BYTES = WIDTH * HEIGHT * 2;

const canvas = document.getElementById("screen");
const ctx = canvas.getContext("2d");

const statusText = document.getElementById("status");
const fpsText = document.getElementById("fps");

const image = ctx.createImageData(WIDTH, HEIGHT);

let ws;
let frameBuffer = new Uint8Array(FRAME_BYTES);
let receivedBytes = 0;
let frameCount = 0;
let lastFPS = Date.now();

function connectCamera() {

  if (ws) {
    ws.close();
  }

  receivedBytes = 0;

  ws = new WebSocket(
    "ws://" + location.hostname + ":81/"
  );

  ws.binaryType = "arraybuffer";

  ws.onopen = function() {
    statusText.innerText = "Da ket noi WebSocket";
  };

  ws.onclose = function() {
    statusText.innerText = "Mat ket noi";
  };

  ws.onerror = function() {
    statusText.innerText = "Loi WebSocket";
  };

  ws.onmessage = function(event) {

    if (!(event.data instanceof ArrayBuffer)) {
      return;
    }

    const data = new Uint8Array(event.data);

    if (receivedBytes + data.length > FRAME_BYTES) {
      receivedBytes = 0;
      return;
    }

    frameBuffer.set(data, receivedBytes);
    receivedBytes += data.length;

    if (receivedBytes === FRAME_BYTES) {

      drawFrame();

      receivedBytes = 0;

      frameCount++;

      const now = Date.now();

      if (now - lastFPS >= 1000) {
        fpsText.innerText = "FPS: " + frameCount;
        frameCount = 0;
        lastFPS = now;
      }
    }
  };
}

function drawFrame() {

  const pixels = image.data;

  for (let i = 0; i < WIDTH * HEIGHT; i++) {

    const index = i * 2;

    // RGB565 little endian
    const rgb = frameBuffer[index] |
                (frameBuffer[index + 1] << 8);

    const r = (rgb >> 11) & 0x1F;
    const g = (rgb >> 5) & 0x3F;
    const b = rgb & 0x1F;

    const p = i * 4;

    pixels[p]     = (r * 255) / 31;
    pixels[p + 1] = (g * 255) / 63;
    pixels[p + 2] = (b * 255) / 31;
    pixels[p + 3] = 255;
  }

  ctx.putImageData(image, 0, 0);
}

connectCamera();

</script>

</body>
</html>
)rawliteral";

// =====================================
// CAMERA INITIALIZATION
// =====================================
bool startCamera() {

  camera_config_t config = {};

  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;

  // Data pins
  config.pin_d0 = PIN_D0;
  config.pin_d1 = PIN_D1;
  config.pin_d2 = PIN_D2;
  config.pin_d3 = PIN_D3;
  config.pin_d4 = PIN_D4;
  config.pin_d5 = PIN_D5;
  config.pin_d6 = PIN_D6;
  config.pin_d7 = PIN_D7;

  // Control pins
  config.pin_xclk = PIN_XCLK;
  config.pin_pclk = PIN_PCLK;
  config.pin_vsync = PIN_VSYNC;
  config.pin_href = PIN_HREF;

  // SCCB
  config.pin_sccb_sda = PIN_SIOD;
  config.pin_sccb_scl = PIN_SIOC;

  config.pin_pwdn = PIN_PWDN;
  config.pin_reset = PIN_RESET;

  // Camera settings
  config.xclk_freq_hz = 10000000;
  config.pixel_format = PIXFORMAT_RGB565;
  config.frame_size = FRAMESIZE_QQVGA;

  // ESP32 khong co PSRAM
  config.fb_count = 1;
  config.fb_location = CAMERA_FB_IN_DRAM;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

  Serial.println("Initializing OV7670...");

  esp_err_t err = esp_camera_init(&config);

  if (err != ESP_OK) {

    Serial.printf(
      "Camera init failed: 0x%x\n",
      err
    );

    return false;
  }

  sensor_t *sensor = esp_camera_sensor_get();

  if (sensor != NULL) {

    Serial.printf(
      "Camera PID: 0x%X\n",
      sensor->id.PID
    );

    sensor->set_framesize(
      sensor,
      FRAMESIZE_QQVGA
    );

    sensor->set_pixformat(
      sensor,
      PIXFORMAT_RGB565
    );
  }

  Serial.println("OV7670 READY!");

  return true;
}

// =====================================
// WEBSOCKET EVENTS
// =====================================
void webSocketEvent(
  uint8_t client,
  WStype_t type,
  uint8_t * payload,
  size_t length
) {

  switch (type) {

    case WStype_CONNECTED:
      Serial.printf(
        "Client %u connected!\n",
        client
      );
      break;

    case WStype_DISCONNECTED:
      Serial.printf(
        "Client %u disconnected!\n",
        client
      );
      break;

    default:
      break;
  }
}

// =====================================
// SETUP
// =====================================
void setup() {

  Serial.begin(115200);
  delay(1000);

  Serial.println();
  Serial.println("================================");
  Serial.println("ESP32 OV7670 WEBSOCKET CAMERA");
  Serial.println("================================");

  // 1. START WIFI FIRST
  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);

  bool apStarted = WiFi.softAP(
    ssid,
    password,
    1,
    false,
    4
  );

  if (apStarted) {

    Serial.println("WIFI AP STARTED!");

    Serial.print("SSID: ");
    Serial.println(ssid);

    Serial.print("PASSWORD: ");
    Serial.println(password);

    Serial.print("IP ADDRESS: ");
    Serial.println(WiFi.softAPIP());
  }
  else {

    Serial.println("WIFI AP FAILED!");
  }

  // 2. HTTP SERVER
  server.on("/", HTTP_GET, []() {

    server.send_P(
      200,
      "text/html",
      webpage
    );

  });

  server.begin();

  Serial.println("HTTP SERVER STARTED!");

  // 3. WEBSOCKET SERVER
  webSocket.begin();
  webSocket.onEvent(webSocketEvent);

  Serial.println("WEBSOCKET STARTED!");

  // 4. CAMERA
  cameraReady = startCamera();

  if (!cameraReady) {

    Serial.println("CAMERA ERROR!");
    Serial.println("WIFI IS STILL RUNNING!");

  }
}

// =====================================
// LOOP
// =====================================
void loop() {

  server.handleClient();

  webSocket.loop();

  // Camera not ready
  if (!cameraReady) {
    delay(10);
    return;
  }

  // No WebSocket client
  if (webSocket.connectedClients() == 0) {
    delay(10);
    return;
  }

  // Capture frame
  camera_fb_t *fb = esp_camera_fb_get();

  if (fb == NULL) {

    Serial.println("Camera capture failed!");

    delay(10);
    return;
  }

  // Check image format and size
  if (
    fb->format == PIXFORMAT_RGB565 &&
    fb->len == FRAME_SIZE
  ) {

    // Send image in small chunks
    for (
      size_t offset = 0;
      offset < fb->len;
      offset += CHUNK_SIZE
    ) {

      size_t chunkLength = fb->len - offset;

      if (chunkLength > CHUNK_SIZE) {
        chunkLength = CHUNK_SIZE;
      }

      webSocket.broadcastBIN(
        fb->buf + offset,
        chunkLength
      );

      webSocket.loop();
    }

  }
  else {

    Serial.printf(
      "Wrong frame: format=%d, size=%u\n",
      fb->format,
      (unsigned int)fb->len
    );

  }

  // Return frame buffer
  esp_camera_fb_return(fb);

  delay(30);
}
