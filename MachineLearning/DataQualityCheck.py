from pathlib import Path

import pandas as pd


BASE = Path(__file__).resolve().parent
DATASET = BASE / "Dataset"
DATASETS = (DATASET / "Train.csv", DATASET / "Test.csv")
SENSORS = ["ax", "ay", "az", "gx", "gy", "gz", "a_mag", "g_mag"]
REQUIRED = {"sample", "ts_ms", "t_esp_ms", "cmd", *SENSORS}
pd.set_option("display.width", 200)


def check_dataset(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Dataset not found: {path}. Run DataPreproccessing.py first.")

    frame = pd.read_csv(path)
    missing = REQUIRED.difference(frame.columns)
    if missing:
        raise ValueError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
    if frame.empty:
        raise ValueError(f"{path.name} contains no rows")

    print(f"\n===== {path.name} =====")
    print("shape:", frame.shape)
    print("missing values:\n", frame.isna().sum()[lambda values: values > 0].to_string(), sep="")
    print("duplicate rows:", frame.duplicated().sum())
    print("duplicate sample ids:", frame["sample"].duplicated().sum())
    print("commands:\n", frame["cmd"].value_counts(dropna=False).to_string(), sep="")
    if "label" in frame.columns:
        print("labels:\n", frame["label"].value_counts(dropna=False).to_string(), sep="")

    for column in ("t_esp_ms", *SENSORS):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    sensor_columns = [column for column in SENSORS if column in frame]
    print("\nsensor stats by command:")
    print(frame.groupby("cmd")[sensor_columns].agg(["mean", "std", "min", "max"]).round(4).to_string())

    delta = frame["t_esp_ms"].diff()
    valid_delta = delta[(delta > 0) & (delta < 500)]
    print("\nsampling interval (ms):")
    print(valid_delta.describe(percentiles=[0.5, 0.95, 0.99]).round(2).to_string())
    print("timestamp resets:", int((delta < 0).sum()), "| gaps >500 ms:", int((delta > 500).sum()))

    axes = ["ax", "ay", "az", "gx", "gy", "gz"]
    print("flat sensor rows:", int((frame[axes].diff() == 0).all(axis=1).sum()))
    print("zero acceleration rows:", int((frame[["ax", "ay", "az"]] == 0).all(axis=1).sum()))
    print("acceleration |axis| >=1.99g:", int((frame[["ax", "ay", "az"]].abs() >= 1.99).sum().sum()))
    print("gyroscope |axis| >=249:", int((frame[["gx", "gy", "gz"]].abs() >= 249).sum().sum()))


def main() -> None:
    for dataset_path in DATASETS:
        check_dataset(dataset_path)


if __name__ == "__main__":
    main()