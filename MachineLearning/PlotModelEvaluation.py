from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd


BASE = Path(__file__).resolve().parent
RESULTS = BASE / "Results"
METRICS = RESULTS / "model_metrics.csv"
OUTPUT = RESULTS / "model_comparison.png"
CONFUSION_OUTPUT = RESULTS / "confusion_matrix_comparison.png"
DISPLAY_NAMES = {
    "isolation_forest_v1": "Isolation Forest V1 (500 ms)",
    "isolation_forest_v2": "Isolation Forest V2 (400 ms)",
    "robust_zscore": "Robust Z-score baseline (500 ms)",
}


def draw_confusion_panel(
    axis,
    metrics_axis,
    row: pd.Series,
    title: str,
) -> None:
    matrix = [
        [int(row["tn"]), int(row["fp"])],
        [int(row["fn"]), int(row["tp"])],
    ]
    image = axis.imshow(
        matrix,
        cmap="Blues",
        interpolation="nearest",
        aspect="equal",
    )
    axis.set_title(title, fontsize=12, weight="bold", loc="left", pad=12)
    axis.set_xlabel("Predicted")
    axis.set_ylabel("Actual")
    axis.set_xticks([0, 1], labels=["Normal", "Anomaly"])
    axis.set_yticks([0, 1], labels=["Normal", "Anomaly"])
    axis.set_xticks([x - 0.5 for x in range(3)], minor=True)
    axis.set_yticks([y - 0.5 for y in range(3)], minor=True)
    axis.grid(which="minor", color="white", linestyle="-", linewidth=2)
    axis.tick_params(which="minor", bottom=False, left=False)
    axis.set_xlim(-0.5, 1.5)
    axis.set_ylim(1.5, -0.5)
    threshold = max(max(values) for values in matrix) / 2
    for row_index in range(2):
        for column_index in range(2):
            name = (("TN", "FP"), ("FN", "TP"))[row_index][column_index]
            value = matrix[row_index][column_index]
            text_color = "white" if value > threshold else "#111827"
            axis.text(
                column_index,
                row_index,
                f"{name}\n{value}",
                ha="center",
                va="center",
                color=text_color,
                fontsize=13,
                weight="bold",
            )

    metrics_axis.axis("off")
    metrics = (
        ("Accuracy", "accuracy"),
        ("Precision", "precision"),
        ("Recall", "recall"),
        ("F1 score", "f1"),
    )
    for index, (label, key) in enumerate(metrics):
        y = 0.82 - index * 0.21
        metrics_axis.text(
            0.05,
            y,
            label,
            fontsize=10,
            va="center",
            color="#334155",
        )
        metrics_axis.text(
            0.95,
            y,
            f"{float(row[key]):.1%}",
            fontsize=11,
            weight="bold",
            ha="right",
            va="center",
            color="#111827",
        )


def plot_confusion_comparison(selected: pd.DataFrame) -> None:
    isolation = selected.loc[selected["model"].eq("isolation_forest_v2")]
    baseline = selected.loc[selected["model"].eq("robust_zscore")]
    if isolation.empty or baseline.empty:
        raise ValueError(
            "Metrics must include all_test window-level results for "
            "isolation_forest_v2 and robust_zscore"
        )
    isolation_row = isolation.iloc[0]
    baseline_row = baseline.iloc[0]

    fig, axes = plt.subplots(
        2,
        2,
        figsize=(10, 7),
        gridspec_kw={"width_ratios": [1.2, 1]},
        constrained_layout=True,
    )
    fig.suptitle(
        "Confusion matrix: best Isolation Forest vs Z-score baseline",
        fontsize=14,
        weight="bold",
        y=0.98,
    )
    draw_confusion_panel(
        axes[0, 0],
        axes[0, 1],
        isolation_row,
        f"Isolation Forest V2 — {int(isolation_row['window_ms'])} ms",
    )
    draw_confusion_panel(
        axes[1, 0],
        axes[1, 1],
        baseline_row,
        f"Robust Z-score baseline — {int(baseline_row['window_ms'])} ms",
    )
    fig.text(
        0.5,
        0.005,
        "Window-level metrics on current combined test set; "
        "overlapping windows are not independent.",
        ha="center",
        fontsize=8,
        color="#475569",
    )
    fig.savefig(CONFUSION_OUTPUT, dpi=180, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    if not METRICS.is_file():
        raise FileNotFoundError(
            f"{METRICS} not found. Run FineTune.py before plotting."
        )
    metrics = pd.read_csv(METRICS)
    required = {
        "model", "split", "level", "accuracy", "precision", "recall", "f1",
    }
    missing = required.difference(metrics.columns)
    if missing:
        raise ValueError(f"Metrics CSV is missing columns: {', '.join(sorted(missing))}")
    selected = metrics[
        metrics["split"].eq("all_test") & metrics["level"].eq("window")
    ].copy()
    if selected.empty:
        raise ValueError("No all_test window-level metrics found")
    selected["display_name"] = selected["model"].map(DISPLAY_NAMES).fillna(
        selected["model"]
    )
    plot_confusion_comparison(selected)
    metrics_to_plot = ["accuracy", "precision", "recall", "f1"]

    fig, axis = plt.subplots(figsize=(11, 6))
    selected.set_index("display_name")[metrics_to_plot].plot(
        kind="bar",
        ax=axis,
        color=["#64748b", "#7c3aed", "#0891b2", "#dc2626"],
        width=0.76,
    )
    axis.set_ylim(0, 1.05)
    axis.set_ylabel("Score")
    axis.set_title("Isolation Forest versions and robust Z-score")
    axis.set_xlabel("")
    axis.grid(axis="y", alpha=0.25)
    axis.legend(loc="lower right", ncols=2)
    axis.tick_params(axis="x", rotation=12)
    for container in axis.containers:
        axis.bar_label(container, fmt="%.2f", padding=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(OUTPUT, dpi=180, bbox_inches="tight")
    plt.close(fig)
    print(f"Confusion matrix comparison: {CONFUSION_OUTPUT}")
    print(f"Plot saved: {OUTPUT}")
    print(selected[["model", "window_ms", "accuracy", "precision", "recall", "f1"]].to_string(index=False))


if __name__ == "__main__":
    main()
