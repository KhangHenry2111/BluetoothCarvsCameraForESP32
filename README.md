# BluetoothCarvsCameraForESP32

Xe ESP32 điều khiển từ máy tính qua **giao diện web** hoặc **tay cầm**, có **camera trực tiếp**, hai cảm biến khoảng cách, cảm biến chuyển động (MPU6050) và **tự tránh vật cản**.

> **Lưu ý:** Tên repo có chữ *Bluetooth* nhưng nhánh `update` giao tiếp hoàn toàn bằng **Wi-Fi**.
>
> Tài liệu này được soạn ngày 14/12/2026 từ mã nguồn, **chưa chạy thử trên phần cứng**. Nếu có sai lệch khi lắp thực tế, vui lòng mở issue hoặc sửa lại.

## Mục lục

- [Tổng quan](#tổng-quan)
- [Chuẩn bị và đấu dây](#chuẩn-bị-và-đấu-dây)
- [Nạp chương trình](#nạp-chương-trình)
- [Chạy giao diện trên máy tính](#chạy-giao-diện-trên-máy-tính)
- [Điều khiển xe](#điều-khiển-xe)
- [Cơ chế an toàn](#cơ-chế-an-toàn)
- [Camera, mất sóng và dữ liệu](#camera-mất-sóng-và-dữ-liệu)
- [Xử lý lỗi thường gặp](#xử-lý-lỗi-thường-gặp)
- [Các file khác trong repo](#các-file-khác-trong-repo)

## Tổng quan

Wi-Fi mặc định do camera phát ra:

| Thông số | Giá trị |
|---|---|
| Tên Wi-Fi (SSID) | `ESP32-CAR` |
| Mật khẩu | `12345678` |

Hệ thống gồm 3 thành phần:

| Thiết bị | Vai trò | Địa chỉ IP | Mã nguồn |
|---|---|---|---|
| ESP32-S3-CAM | Phát Wi-Fi, truyền hình | `192.168.4.10` | `Camera/Camera.ino` (Arduino) |
| ESP32 trên xe | Điều khiển động cơ và cảm biến | `192.168.4.1` | `Car/Car-ControllerFinal.py` (MicroPython) |
| Máy tính | Giao diện điều khiển | Được cấp tự động | `Client/UI.py` (Python) |

## Chuẩn bị và đấu dây

### Phần cứng

- ESP32-S3-CAM (nên có PSRAM)
- Một board ESP32 (đặt trên xe)
- Mạch cầu H L298N, động cơ và khung xe
- 2 cảm biến siêu âm HC-SR04
- Cảm biến MPU6050
- Nguồn pin
- Tay cầm Xbox, PS hoặc USB (tùy chọn)

### Sơ đồ chân (GPIO của ESP32 trên xe)

| Linh kiện | Chân trên linh kiện | GPIO của ESP32 xe |
|---|---|---|
| L298N | IN1, IN2, IN3, IN4 | 26, 27, 33, 25 |
| HC-SR04 trước | TRIG, ECHO | 18, 19 |
| HC-SR04 sau | TRIG, ECHO | 32, 35 |
| MPU6050 | SDA, SCL | 15, 4 (dự phòng 21, 22) |

### Lưu ý khi đấu dây

- Chân **ECHO** của HC-SR04 xuất **5 V**, cần **cầu phân áp xuống 3,3 V** trước khi vào ESP32.
- Code **không điều khiển ENA, ENB**, nên giữ nguyên jumper trên L298N.
- Nối chung **GND** giữa ESP32, L298N và nguồn.

## Nạp chương trình

### Camera (ESP32-S3-CAM)

1. Cài Arduino IDE và gói board ESP32 của Espressif.
2. Mở `Camera/Camera.ino`, chọn board **ESP32S3 Dev Module** và đặt PSRAM là **OPI PSRAM** (với board có OPI PSRAM).
3. Kiểm tra sơ đồ chân camera ở đầu file có khớp board của bạn không, rồi nạp.
4. Mở Serial Monitor ở tốc độ **115200**. Thấy thông báo phát Wi-Fi thành công là được. Đèn LED nháy liên tục nghĩa là không khởi tạo được camera.

### Xe (ESP32)

1. Nạp firmware MicroPython cho ESP32, ví dụ bằng Thonny.
2. Mở `Car/Car-ControllerFinal.py` và lưu vào board với tên `main.py` để tự chạy khi cấp điện.
3. Bật camera trước, sau đó khởi động xe. Serial sẽ báo `WIFI STA OK` khi xe đã vào mạng.

Firmware này không cần cài thêm thư viện, nên có thể bỏ qua `DownloadDependencies.py`.

## Chạy giao diện trên máy tính

Cài thư viện khi máy còn Internet:

```bash
git clone -b update https://github.com/KhangHenry2111/BluetoothCarvsCameraForESP32.git
cd BluetoothCarvsCameraForESP32
pip install aiohttp pygame
```

Mỗi lần sử dụng:

1. Cấp điện cho camera, đợi nó phát Wi-Fi.
2. Cấp điện cho xe.
3. Kết nối máy tính vào Wi-Fi `ESP32-CAR` (lúc này máy sẽ **không có Internet**).
4. Chạy:
   ```bash
   python Client/UI.py
   ```
5. Trình duyệt tự mở `http://127.0.0.1:8000`. Kiểm tra mục **ESP32** báo đã kết nối và khung camera có hình.

Dừng chương trình bằng `Ctrl+C` trong cửa sổ terminal.

## Điều khiển xe

### Trên web

Nhấn giữ nút **LÊN, XUỐNG, TRÁI, PHẢI** để chạy và thả ra để dừng. Giao diện hiện chưa có điều khiển bằng bàn phím.

### Bằng tay cầm

| Tay cầm | Tác dụng |
|---|---|
| D-pad hoặc cần gạt trái | Tiến, lùi, xoay trái, xoay phải |
| Nút số 0 hoặc 1 (A, B trên Xbox) | Dừng khẩn |

Muốn kiểm tra tay cầm, chạy `python esp32.py`. File này chỉ in trạng thái nút và cần gạt, **không điều khiển xe**.

## Cơ chế an toàn

| Tình huống | Xe phản ứng |
|---|---|
| Vật cản phía trước hoặc sau dưới 12 cm | Chặn chạy về phía đó |
| Vật cản dưới 10 cm | Tự chạy ngược ra đến khoảng 16 cm, tối đa 1,8 giây |
| Vật cản dưới 10 cm khi muốn xoay | Từ chối xoay |
| Kẹt cả hai đầu (đều dưới 12 cm) | Tự căn vào giữa |
| Quá 1 giây không nhận lệnh | Dừng động cơ |
| Không còn thiết bị điều khiển nào kết nối | Dừng động cơ |

> **Cảnh báo:** Cảm biến không đọc được (quá gần dưới 2 cm, quá xa hoặc đứt dây) được xem như **không có vật cản**, nên vẫn cần quan sát xe khi chạy.

## Camera, mất sóng và dữ liệu

- Nút **QVGA** và **VGA** đổi độ phân giải, nút **Lật** lật dọc hình, nút **↻** kết nối lại.
- Nên để chế độ **WS**. Chế độ **MJPEG** trỏ tới cổng 81, nhưng firmware camera hiện không mở cổng này.
- Có thể xem camera trực tiếp tại `http://192.168.4.10/`.

### Ảnh khi mất sóng

Khi mất kết nối với máy tính quá 3 giây, camera tự chụp ảnh 96x96, mỗi 2 giây một ảnh, lưu tạm trong PSRAM. Khi kết nối lại, ảnh được tải về `Client/offline_captures/<ngày>/`.

- Nút **Kho ảnh**: xem ảnh đã tải về.
- Nút **Xóa RAM**: xóa bộ đệm trên camera, kể cả ảnh chưa kịp tải.

### Xuất dữ liệu cảm biến

Nút **Xuất CSV** lưu tối đa 600 mẫu gần nhất gồm khoảng cách, gia tốc, góc quay, góc nghiêng và nhiệt độ.

## Xử lý lỗi thường gặp

| Hiện tượng | Cách kiểm tra |
|---|---|
| Không thấy Wi-Fi `ESP32-CAR` | Kiểm tra nguồn camera và Serial Monitor |
| ESP32 chưa kết nối | Kiểm tra máy tính đúng Wi-Fi, xe đã báo `WIFI STA OK` |
| Bấm nút nhưng xe không chạy | Xem thông báo vật cản, nguồn động cơ, dây IN1 đến IN4 |
| Bánh quay ngược chiều | Đảo hai dây của động cơ bị ngược |
| Không có số đo khoảng cách | Kiểm tra nguồn 5 V, cầu phân áp, chân TRIG và ECHO |
| MPU6050 không có dữ liệu | Kiểm tra SDA, SCL, nguồn |
| Tay cầm không nhận | Cài `pygame`, cắm lại tay cầm, chạy `esp32.py` |

## Các file khác trong repo

| File | Ghi chú |
|---|---|
| `Car/Car_Controller.py`, `Car/WifiHost.py` | Bản cũ, xe tự phát Wi-Fi. **Không dùng chung** với cấu hình ở trên |
| `Car/TestMotor.py`, `Car/TestUltrasonic.py` | Dùng sơ đồ chân cũ, phải sửa theo mục [Sơ đồ chân](#sơ-đồ-chân-gpio-của-esp32-trên-xe) trước khi test |
| `Client/TestController/Controller.py` | Điều khiển thử bằng tay cầm, không cần giao diện web |
| `ESP32_OV7670_WebSocket.ino` | Chương trình riêng cho camera OV7670, không thuộc quy trình này |
| `*.csv` | Dữ liệu cảm biến đã thu thập |
| `123.py` | Chọn tên ngẫu nhiên, không liên quan đến xe |
