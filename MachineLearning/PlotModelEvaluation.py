from pathlib import Path

import joblib
import matplotlib.pyplot as plt
import pandas as pd


DATA = Path(__file__).resolve().parent / "Dataset"
TEST_INPUT = DATA / "Test.csv"
EVALUATION = DATA / "test_evaluation.csv"
MODEL = DATA / "isolation_forest.joblib"
OUTPUT = DATA / "test_evaluation.png"
NORMAL_LABELS = {"normal", "binh_thuong", "bình_thường", "healthy", "0"}
COLORS = ["#2f855a", "#d97706", "#dc2626", "#2563eb", "#7c3aed", "#0891b2"]


def display_label(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in NORMAL_LABELS:
        return "Bình thường"
    if normalized in {"", "unlabeled", "nan", "none"}:
        return "Chưa gán nhãn"
    return value


def load_evaluation(bundle: dict) -> pd.DataFrame:
    required = {"label", "predicted_anomaly", "anomaly_score"}
    if EVALUATION.is_file():
        existing = pd.read_csv(EVALUATION)
        if required.issubset(existing.columns):
            return existing

    if not TEST_INPUT.is_file():
        raise FileNotFoundError(f"Test dataset not found: {TEST_INPUT}. Run DataPreproccessing.py first.")
    if not bundle.get("features") or bundle.get("gyro_bias") is None:
        raise ValueError("Model bundle must include features and gyro_bias; run FineTune.py first.")

    try:
        from .FineTune import extract_features
    except ImportError:
        from FineTune import extract_features

    evaluation = extract_features(TEST_INPUT, float(bundle["gyro_bias"]))
    if evaluation.empty:
        raise ValueError(f"No eligible movement windows found in {TEST_INPUT.name}")
    features = bundle["features"]
    missing_features = set(features).difference(evaluation.columns)
    if missing_features:
        raise ValueError(f"Test windows are missing model features: {', '.join(sorted(missing_features))}")

    model = bundle["model"]
    evaluation.insert(0, "evaluation_sample", range(1, len(evaluation) + 1))
    evaluation["predicted_anomaly"] = model.predict(evaluation[features]) == -1
    evaluation["anomaly_score"] = -model.score_samples(evaluation[features])
    evaluation["dataset"] = TEST_INPUT.name
    evaluation.to_csv(EVALUATION, index=False)
    print(f"Test predictions saved: {EVALUATION}")
    return evaluation


def main() -> None:
    if not MODEL.is_file():
        raise FileNotFoundError(f"Trained model not found: {MODEL}")

    bundle = joblib.load(MODEL)
    frame = load_evaluation(bundle)
    required = {"label", "predicted_anomaly", "anomaly_score"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"{EVALUATION.name} is missing columns: {', '.join(sorted(missing))}")
    if frame.empty:
        raise ValueError(f"{EVALUATION.name} contains no evaluation rows")

    frame["label"] = frame["label"].fillna("unlabeled").astype(str)
    frame["label_display"] = frame["label"].map(display_label)
    frame["predicted_anomaly"] = frame["predicted_anomaly"].astype(str).str.strip().str.lower().map(
        {"true": True, "false": False, "1": True, "0": False}
    )
    frame["anomaly_score"] = pd.to_numeric(frame["anomaly_score"], errors="coerce")
    if frame["predicted_anomaly"].isna().any() or frame["anomaly_score"].isna().any():
        raise ValueError("Evaluation CSV has invalid predictions or anomaly scores")

    threshold = float(-bundle["model"].offset_)
    groups = list(frame.groupby("label_display", sort=False))
    labels = [label for label, _ in groups]
    rates = [float(rows["predicted_anomaly"].mean()) for _, rows in groups]
    counts = [len(rows) for _, rows in groups]
    colors = [COLORS[index % len(COLORS)] for index in range(len(labels))]

    fig, (rate_ax, score_ax) = plt.subplots(1, 2, figsize=(13, 5.8))
    fig.suptitle("Đánh giá Isolation Forest trên Test.csv", fontsize=15, weight="bold")

    positions = list(range(len(labels)))
    bars = rate_ax.bar(positions, rates, color=colors, width=0.65)
    rate_ax.set_xticks(positions, labels, rotation=15, ha="right")
    rate_ax.set_ylim(0, 1.12)
    rate_ax.set_ylabel("Tỷ lệ dự đoán bất thường")
    rate_ax.set_title("Tỷ lệ báo bất thường theo nhãn")
    rate_ax.grid(axis="y", alpha=0.25)
    for bar, rate, count in zip(bars, rates, counts):
        rate_ax.text(
            bar.get_x() + bar.get_width() / 2,
            rate + 0.025,
            f"{rate:.1%}\n(n={count})",
            ha="center",
            va="bottom",
            fontsize=9,
        )

    score_data = [rows["anomaly_score"].to_numpy() for _, rows in groups]
    box = score_ax.boxplot(
        score_data,
        positions=positions,
        widths=0.55,
        patch_artist=True,
        showmeans=True,
    )
    for patch, color in zip(box["boxes"], colors):
        patch.set_facecolor(color)
        patch.set_alpha(0.65)
    score_ax.axhline(
        threshold,
        color="#111827",
        linestyle="--",
        linewidth=1.5,
        label=f"Ngưỡng = {threshold:.4f}",
    )
    score_ax.set_xticks(positions, labels, rotation=15, ha="right")
    score_ax.set_ylabel("Anomaly score (cao hơn = bất thường hơn)")
    score_ax.set_title("Phân bố anomaly score")
    score_ax.grid(axis="y", alpha=0.25)
    score_ax.legend(loc="best")

    normalized = frame["label"].str.strip().str.lower()
    normal_rows = normalized.isin(NORMAL_LABELS)
    fault_rows = ~normal_rows & ~normalized.isin({"", "unlabeled", "nan", "none"})
    note_parts = [f"Ngưỡng anomaly score: {threshold:.4f}"]
    if normal_rows.any():
        fpr = float(frame.loc[normal_rows, "predicted_anomaly"].mean())
        note_parts.append(f"FPR nhãn bình thường: {fpr:.1%} (n={int(normal_rows.sum())})")
    if fault_rows.any():
        recall = float(frame.loc[fault_rows, "predicted_anomaly"].mean())
        note_parts.append(f"Recall nhãn lỗi: {recall:.1%} (n={int(fault_rows.sum())})")
    if not normal_rows.any() and not fault_rows.any():
        note_parts.append("Test.csv chưa có nhãn thực; biểu đồ chỉ thể hiện tỷ lệ dự đoán.")
    fig.text(0.5, 0.015, " | ".join(note_parts), ha="center", va="bottom", fontsize=8.5, color="#374151")
    fig.tight_layout(rect=(0, 0.09, 1, 0.93))
    fig.savefig(OUTPUT, dpi=180, bbox_inches="tight")
    plt.close(fig)

    print(f"Biểu đồ: {OUTPUT}")
    print(f"Cửa sổ test: {len(frame)}")
    print(f"Tỷ lệ dự đoán bất thường: {frame['predicted_anomaly'].mean():.1%}")
    print(f"Ngưỡng anomaly score: {threshold:.6f}")


if __name__ == "__main__":
    main()