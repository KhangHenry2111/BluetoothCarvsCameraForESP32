from __future__ import annotations

import subprocess
import sys
from pathlib import Path


BASE = Path(__file__).resolve().parent
STEPS = (
    "DataPreproccessing.py",
    "DataQualityCheck.py",
    "FineTune.py",
    "PlotModelEvaluation.py",
)


def main() -> None:
    for index, script in enumerate(STEPS, start=1):
        path = BASE / script
        if not path.is_file():
            raise FileNotFoundError(f"Pipeline step is missing: {path}")
        print(f"\n[{index}/{len(STEPS)}] Running {script}", flush=True)
        subprocess.run([sys.executable, str(path)], cwd=BASE, check=True)
    print("\nMachineLearning pipeline completed successfully.")


if __name__ == "__main__":
    main()
