from __future__ import annotations

from pathlib import Path

import yaml
from ultralytics import YOLO


CONFIG_PATH = Path(
    "training/config/flower_mapper.yaml"
)


def main() -> None:

    with CONFIG_PATH.open(
        "r",
        encoding="utf-8",
    ) as file:
        config = yaml.safe_load(file)

    run_name = config["training"]["run_name"]

    model_path = (
        Path(config["training"]["project"])
        / run_name
        / "weights"
        / "best.pt"
    )

    if not model_path.exists():

        raise FileNotFoundError(
            f"Best model not found: {model_path}"
        )

    model = YOLO(
        str(model_path)
    )

    exported = model.export(
        format="onnx",
        imgsz=config["training"]["image_size"],
        simplify=True,
        opset=12,
    )

    print()
    print("================================")
    print("ONNX EXPORT")
    print("================================")
    print(f"Exported: {exported}")


if __name__ == "__main__":
    main()