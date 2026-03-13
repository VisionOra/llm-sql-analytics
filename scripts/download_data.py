"""Download the Gaming & Mental Health dataset from Kaggle into data/."""

import shutil
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
TARGET_FILE = DATA_DIR / "gaming_mental_health_10M_40features.csv"


def main() -> int:
    if TARGET_FILE.exists():
        print(f"Dataset already exists at {TARGET_FILE} — skipping download.")
        return 0

    try:
        import kagglehub
    except ModuleNotFoundError:
        print("ERROR: kagglehub not installed. Run: python3 -m pip install kagglehub")
        return 1

    print("Downloading dataset from Kaggle...")
    downloaded_path = Path(kagglehub.dataset_download("sharmajicoder/gaming-and-mental-health"))
    print(f"Downloaded to: {downloaded_path}")

    # Find the CSV in the downloaded directory
    csv_file = None
    for f in downloaded_path.rglob("gaming_mental_health_10M_40features.csv"):
        csv_file = f
        break

    if csv_file is None:
        # Fall back: look for any CSV
        csvs = list(downloaded_path.rglob("*.csv"))
        if csvs:
            csv_file = csvs[0]
            print(f"Expected CSV not found by name, using: {csv_file.name}")

    if csv_file is None:
        print(f"ERROR: No CSV found in {downloaded_path}")
        print("Contents:", list(downloaded_path.rglob("*")))
        return 1

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Copying {csv_file.name} -> {TARGET_FILE}")
    shutil.copy2(csv_file, TARGET_FILE)
    print(f"Done. Dataset saved to {TARGET_FILE} ({TARGET_FILE.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
