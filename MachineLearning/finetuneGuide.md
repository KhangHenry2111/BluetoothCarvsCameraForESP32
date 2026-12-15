# Hướng dẫn pipeline MachineLearning

Tài liệu này mô tả pipeline anomaly detection hiện tại trong thư mục
`MachineLearning`: từ các CSV nguồn, tiền xử lý và trích đặc trưng, huấn luyện
Isolation Forest, so sánh với robust Z-score, đến chấm log mới.

## 1. Chạy toàn bộ pipeline

Mở PowerShell tại thư mục `MachineLearning`:

```powershell
cd D:\IOT\BluetoothCarvsCameraForESP32\MachineLearning
python .\run_pipeline.py
```

`run_pipeline.py` thực thi lần lượt các bước dưới đây và dừng ngay nếu có bước
nào lỗi:

1. `DataPreproccessing.py` — đọc CSV nguồn, gắn nhãn/vai trò, tính đặc trưng,
   tạo train/test.
2. `DataQualityCheck.py` — kiểm tra schema, nhãn, giá trị thiếu và giá trị
   đặc trưng không hợp lệ.
3. `FineTune.py` — fit các model, hiệu chỉnh ngưỡng trên dữ liệu normal riêng,
   đánh giá trên test.
4. `PlotModelEvaluation.py` — tạo biểu đồ so sánh và confusion matrix.

Có thể chạy từng bước thủ công theo đúng thứ tự:

```powershell
python .\DataPreproccessing.py
python .\DataQualityCheck.py
python .\FineTune.py
python .\PlotModelEvaluation.py
```

Cần cài `pandas`, `numpy`, `scikit-learn`, `joblib`, `matplotlib` trong Python
environment đang dùng.

## 2. Dữ liệu đầu vào và cách chia tập

Các bản sao đầu vào nằm trong `RawSources`. Pipeline chỉ đọc thư mục này và
không sửa các file nguồn.

| CSV nguồn | Vai trò | Nhãn |
|---|---|---|
| `Train_raw.csv` | Huấn luyện | `binh_thuong` |
| `normal_session_2.csv` | Huấn luyện | `binh_thuong` |
| `normal_session_1.csv` | Hiệu chỉnh ngưỡng | `binh_thuong` |
| `Test_labeled.csv` | Đánh giá | Nhãn có sẵn trong file |
| `fault_final_voltage_sag.csv` | Đánh giá lỗi sụt áp | `bat_thuong` |
| `fault_missing_front_left_wheel.csv` | Đánh giá lỗi thiếu bánh | `bat_thuong` |
| `normal_session_3_power_glitches.csv` | Stress/exploration; không fit model | `unknown` |
| `merged_unlabeled.csv` | Loại khỏi train/test vì chưa xác minh nhãn | `unknown` |

`Train.csv` chỉ lấy cửa sổ chuyển động đã gán nhãn normal từ hai nguồn train.
`normal_session_1.csv` chỉ dùng hiệu chỉnh ngưỡng; không đưa vào train hoặc
test. `Test.csv` chứa các cửa sổ đã gán nhãn từ `Test_labeled.csv`, bản ghi sụt
áp và bản ghi thiếu bánh. Các mẫu từ stress/unlabeled vẫn được lưu trong
`Preprocessed.csv` để truy nguyên nhưng không tham gia huấn luyện hay metric
test.

## 3. Các file dữ liệu được tạo

Chạy `DataPreproccessing.py` sẽ tạo bốn CSV trong `Dataset`:

- `RawData.csv` — các dòng nguồn đã gộp, kèm `dataset_file`, `source_file`,
  `role` và `label`.
- `Preprocessed.csv` — đặc trưng cửa sổ 400 ms và 500 ms, cùng thông tin nguồn,
  segment, nhãn và cấu hình cửa sổ.
- `Train.csv` — cửa sổ normal dùng để fit model.
- `Test.csv` — cửa sổ normal/anomaly dùng để đánh giá.

Các cửa sổ được tạo riêng trong từng file nguồn và segment; segment mới bắt
đầu khi lệnh thay đổi, thời gian ESP32 không tăng, hoặc khoảng cách timestamp
lớn hơn 200 ms. Chỉ các lệnh `len` và `xuong` được đưa vào trích đặc trưng.
Không ghép cửa sổ qua lần reset timer hoặc qua file khác.

## 4. Model và phiên bản

`FineTune.py` tạo ba model trong `Models`:

- `isolation_forest_v1.joblib` — IF cửa sổ 500 ms; bản IF có F1 thấp hơn trong
  lần đánh giá hiện tại.
- `isolation_forest_v2.joblib` — IF cửa sổ 400 ms; bản IF có F1 cao hơn trong
  lần đánh giá hiện tại.
- `robust_zscore.joblib` — baseline robust Z-score cửa sổ 500 ms.

`Models/Legacy/isolation_forest_legacy_1s.joblib` là model cũ được lưu để tham
khảo. Nó không được dùng trong pipeline hiện tại.

V1/V2 chỉ thể hiện thứ hạng F1 của hai IF trên bộ dữ liệu và cấu hình hiện tại;
không phải bảo đảm thứ hạng trên bản ghi mới. Khi chạy lại pipeline, hai model
được fit lại và file model hiện tại trong `Models` sẽ được cập nhật.

## 5. Metric hiện tại

Các số bên dưới là window-level trên tập test gộp hiện có:

| Model | Cửa sổ | TN | FP | FN | TP | Accuracy | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| IF V1 | 500 ms | 40 | 3 | 38 | 76 | 73,9% | 96,2% | 66,7% | 78,8% |
| IF V2 | 400 ms | 55 | 7 | 33 | 122 | 81,6% | 94,6% | 78,7% | **85,9%** |
| Robust Z-score | 500 ms | 37 | 6 | 28 | 86 | 78,3% | 93,5% | 75,4% | 83,5% |

Các cửa sổ chồng lấn, nên không độc lập thống kê. Hơn nữa, bản ghi sụt áp đã
được dùng trong quá trình chọn đặc trưng/cấu hình trước đó. Vì vậy, các metric
trên là kết quả thử nghiệm, không phải ước lượng khách quan cho các lần thu
mới. Xem thêm metric theo từng nguồn và theo segment trong `Results/model_metrics.csv`.

## 6. Kết quả và biểu đồ

`FineTune.py` ghi kết quả vào `Results`:

- `model_metrics.csv` — confusion counts, Accuracy, Precision, Recall, F1 và
  false-positive rate theo model, nguồn và cấp độ window/segment.
- `model_predictions.csv` — nhãn thực, anomaly score, ngưỡng và dự đoán của
  từng cửa sổ.
- `run_summary.json` — cấu hình model cùng nguồn train, calibration và test.
- `model_comparison.png` — biểu đồ so sánh các metric giữa các model.
- `confusion_matrix_comparison.png` — confusion matrix Matplotlib của IF V2 và
  robust Z-score baseline.

Chỉ tạo lại biểu đồ sau khi đã chạy `FineTune.py`:

```powershell
python .\PlotModelEvaluation.py
```

## 7. Chấm một log mới

Sau khi có model trong `Models`, có thể chấm CSV IMU mới:

```powershell
python .\EvaluateIMULog.py "D:\path\to\imu_log.csv" --model .\Models\isolation_forest_v2.joblib
python .\EvaluateIMULog.py "D:\path\to\imu_log.csv" --model .\Models\isolation_forest_v1.joblib
python .\EvaluateIMULog.py "D:\path\to\imu_log.csv" --model .\Models\robust_zscore.joblib
```

Để chỉ định đường dẫn file dự đoán:

```powershell
python .\EvaluateIMULog.py "D:\path\to\imu_log.csv" --model .\Models\isolation_forest_v2.joblib --output .\Results\new_log_predictions.csv
```

Input cần có các cột timestamp, lệnh điều khiển và IMU như những CSV trong
`RawSources`. Script chỉ tạo cửa sổ từ dữ liệu chuyển động đủ độ dài; nếu
không có cửa sổ hợp lệ, chương trình sẽ báo lỗi thay vì tạo kết quả rỗng.
