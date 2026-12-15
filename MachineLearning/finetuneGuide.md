# Pipeline huấn luyện và đánh giá IMU

## Luồng xử lý

```text
Dataset/RawData.json (ưu tiên) hoặc Dataset/RawData.csv (fallback)
    -> DataPreproccessing.py
       -> Dataset/Train.csv
       -> Dataset/Test.csv
    -> DataQualityCheck.py (kiểm tra riêng train và test)
    -> FineTune.py (chọn cấu hình/fit bằng train, đánh giá bằng test)
       -> Dataset/isolation_forest.joblib
       -> Dataset/test_evaluation.csv
    -> PlotModelEvaluation.py
       -> Dataset/test_evaluation.png
```

Chạy các lệnh từ thư mục `MachineLearning` theo thứ tự:

```powershell
python .\DataPreproccessing.py
python .\DataQualityCheck.py
python .\FineTune.py
python .\PlotModelEvaluation.py
```

## Raw input và preprocessing

Mặc định preprocessing tìm `Dataset/RawData.json`. JSON được hỗ trợ ở một trong hai dạng:

```json
[{"sample": 1, "ts_ms": 1000, "t_esp_ms": 20, "cmd": "dung"}]
```

Hoặc object có danh sách record trong khóa `records`, `data` hay `samples`. Mỗi record vẫn cần đủ các trường IMU như schema trong `RawData.csv`, gồm `sample`, `ts_ms`, `t_esp_ms`, `cmd`, `auto`, các trục IMU, `pitch`, `roll`, `temp`, `a_mag` và `g_mag`. Nếu không có `RawData.json`, script dùng `Dataset/RawData.csv` để tương thích dữ liệu hiện có.

Preprocessing kiểm tra giá trị, loại record không hợp lệ, tính lại `a_mag`/`g_mag`, sau đó chia theo segment. Segment mới bắt đầu khi lệnh đổi, timestamp không tăng hoặc khoảng lấy mẫu vượt 200 ms. Các segment được xáo trộn có seed cố định rồi chia 80/20; mọi record trong cùng segment luôn ở cùng một tập. Output `Train.csv` và `Test.csv` chứa các record cảm biến đã làm sạch, không phải feature windows. Các trường bổ sung như `label` được giữ lại nếu có trong raw input.

Trong workspace hiện tại chưa có `RawData.json`; do đó chạy ngay sẽ dùng `RawData.csv`. Nếu muốn pipeline chạy từ JSON, đặt file ở `MachineLearning/Dataset/RawData.json` theo schema trên. Khi preprocessing chạy thành công, hai file `Train.csv` và `Test.csv` sẽ được tạo/cập nhật từ raw input.

## Quality check

`DataQualityCheck.py` đọc lần lượt `Dataset/Train.csv` và `Dataset/Test.csv`. Báo cáo kích thước, giá trị thiếu, trùng lặp, phân bố lệnh/nhãn, thống kê cảm biến theo lệnh, khoảng lấy mẫu, timestamp reset, dữ liệu cảm biến đứng, mẫu gia tốc bằng 0 và giá trị gần ngưỡng cảm biến. Script chỉ báo cáo; không tự chỉnh dữ liệu.

## Fine-tune và đánh giá

`FineTune.py` trích cửa sổ chuyển động tiến/lùi dài 1.000 ms, bước 250 ms, tối thiểu 15 mẫu mỗi cửa sổ và bỏ 300 ms đầu sau khi segment bắt đầu. Gyro bias lấy từ median `gz` ở các record `cmd == "dung"` trong `Train.csv`, rồi được dùng nhất quán cho train/test.

Các cấu hình Isolation Forest được so sánh bằng validation nội bộ tách theo segment từ `Train.csv`. Cấu hình có FPR validation gần contamination đã đặt nhất được chọn; model cuối cùng được fit lại bằng toàn bộ cửa sổ train. `Test.csv` không tham gia chọn cấu hình hoặc fit model, chỉ được chấm một lần sau khi model đã cố định.

Output:

- `Dataset/isolation_forest.joblib`: model, feature schema, gyro bias và cấu hình.
- `Dataset/test_evaluation.csv`: mỗi cửa sổ từ `Test.csv`, nhãn nếu có, dự đoán và anomaly score.
- `Dataset/test_evaluation.png`: tỷ lệ bị báo bất thường theo nhãn và phân bố anomaly score.

Nếu test có nhãn bình thường (`normal`, `binh_thuong` hoặc `healthy`) và nhãn lỗi, CSV console/biểu đồ có thể diễn giải FPR và recall. Nếu không có nhãn thực, kết quả chỉ là tỷ lệ dự đoán bất thường; không xem đó là độ chính xác.

## Chấm điểm log mới

Sau khi có model, có thể chấm một CSV IMU khác bằng:

```powershell
python .\EvaluateIMULog.py 'D:\path\to\imu_log.csv'
```

Script tạo file `<tên_log>_predictions.csv` cạnh log đầu vào, trừ khi truyền thêm `--output`.