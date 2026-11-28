from __future__ import annotations

from pathlib import Path
import json

import cv2
import numpy as np


def mask_to_yolo_polygons(
    mask_path: str | Path,
    min_area: float = 200.0,
    epsilon_ratio: float = 0.0025,
) -> list[list[float]]:
    """
    Convert a binary flower mask into YOLO segmentation polygons.

    WHITE = flower
    BLACK = background

    Returns:
        [
            [x1, y1, x2, y2, ...],
            ...
        ]

    Coordinates are normalized to [0, 1].
    """

    mask = cv2.imread(
        str(mask_path),
        cv2.IMREAD_GRAYSCALE,
    )

    if mask is None:
        raise ValueError(
            f"Could not read mask: {mask_path}"
        )

    _, binary = cv2.threshold(
        mask,
        127,
        255,
        cv2.THRESH_BINARY,
    )

    height, width = binary.shape

    contours, _ = cv2.findContours(
        binary,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_NONE,
    )

    polygons: list[list[float]] = []

    for contour in contours:

        area = cv2.contourArea(contour)

        if area < min_area:
            continue

        perimeter = cv2.arcLength(
            contour,
            True,
        )

        epsilon = (
            perimeter *
            epsilon_ratio
        )

        polygon = cv2.approxPolyDP(
            contour,
            epsilon,
            True,
        )

        if len(polygon) < 3:
            continue

        points = polygon.reshape(-1, 2)

        normalized: list[float] = []

        for x, y in points:

            nx = float(x) / width
            ny = float(y) / height

            normalized.extend([
                round(np.clip(nx, 0.0, 1.0), 6),
                round(np.clip(ny, 0.0, 1.0), 6),
            ])

        polygons.append(normalized)

    polygons.sort(
        key=lambda p: len(p),
        reverse=True,
    )

    return polygons


def save_yolo_label(
    mask_path: str | Path,
    output_path: str | Path,
) -> None:

    polygons = mask_to_yolo_polygons(
        mask_path
    )

    output_path = Path(output_path)
    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    lines = []

    for polygon in polygons:

        # class 0 = flower
        line = (
            "0 "
            + " ".join(
                f"{value:.6f}"
                for value in polygon
            )
        )

        lines.append(line)

    output_path.write_text(
        "\n".join(lines) + (
            "\n" if lines else ""
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":

    mask = Path(
        "training/annotations/raw/masks/daisy_001.png"
    )

    output = Path(
        "training/dataset/labels/train/daisy_001.txt"
    )

    save_yolo_label(
        mask,
        output,
    )

    print(f"Created: {output}")