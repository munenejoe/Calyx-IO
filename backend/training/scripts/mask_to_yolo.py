from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


# ---------------------------------------------------------
# PATHS
# ---------------------------------------------------------

IMAGE_DIR = Path("training/annotations/raw/images")
MASK_DIR = Path("training/annotations/raw/masks")

YOLO_OUTPUT_DIR = Path("training/annotations/exports/yolo")
JSON_OUTPUT_DIR = Path("training/annotations/exports/json")
DEBUG_OUTPUT_DIR = Path("training/annotations/exports/debug")


# ---------------------------------------------------------
# CONFIG
# ---------------------------------------------------------

MASK_THRESHOLD = 127
MIN_COMPONENT_AREA = 200

# Smaller epsilon preserves fine flower edges.
POLYGON_EPSILON_RATIO = 0.0025


IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
}


# ---------------------------------------------------------
# HELPERS
# ---------------------------------------------------------

def ensure_directories() -> None:
    YOLO_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    JSON_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    DEBUG_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_mask(path: Path) -> np.ndarray:
    """
    Load a Gemini-generated mask.

    Any non-dark pixel becomes foreground.
    """
    mask = cv2.imread(
        str(path),
        cv2.IMREAD_GRAYSCALE,
    )

    if mask is None:
        raise ValueError(f"Unable to read mask: {path}")

    _, binary = cv2.threshold(
        mask,
        MASK_THRESHOLD,
        255,
        cv2.THRESH_BINARY,
    )

    return binary


def clean_mask(mask: np.ndarray) -> np.ndarray:
    """
    Light cleanup only.

    We deliberately avoid aggressive morphology because
    the purpose of this dataset is to preserve real flower
    boundaries.
    """

    kernel = np.ones((3, 3), np.uint8)

    cleaned = cv2.morphologyEx(
        mask,
        cv2.MORPH_CLOSE,
        kernel,
        iterations=1,
    )

    return cleaned


def extract_contours(mask: np.ndarray) -> list[np.ndarray]:
    contours, _ = cv2.findContours(
        mask,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_NONE,
    )

    valid = []

    for contour in contours:
        area = cv2.contourArea(contour)

        if area < MIN_COMPONENT_AREA:
            continue

        valid.append(contour)

    valid.sort(
        key=cv2.contourArea,
        reverse=True,
    )

    return valid


def simplify_contour(
    contour: np.ndarray,
) -> np.ndarray:

    perimeter = cv2.arcLength(
        contour,
        True,
    )

    epsilon = (
        POLYGON_EPSILON_RATIO *
        perimeter
    )

    simplified = cv2.approxPolyDP(
        contour,
        epsilon,
        True,
    )

    return simplified


def normalize_polygon(
    contour: np.ndarray,
    width: int,
    height: int,
) -> list[float]:

    points = contour.reshape(-1, 2)

    normalized = []

    for x, y in points:
        nx = float(x) / float(width)
        ny = float(y) / float(height)

        nx = float(np.clip(nx, 0.0, 1.0))
        ny = float(np.clip(ny, 0.0, 1.0))

        normalized.extend([
            nx,
            ny,
        ])

    return normalized


def raw_polygon(
    contour: np.ndarray,
) -> list[list[int]]:

    points = contour.reshape(-1, 2)

    return [
        [int(x), int(y)]
        for x, y in points
    ]


def polygon_centre(
    contour: np.ndarray,
) -> tuple[float, float]:

    moments = cv2.moments(contour)

    if moments["m00"] == 0:
        points = contour.reshape(-1, 2)

        x = float(np.mean(points[:, 0]))
        y = float(np.mean(points[:, 1]))

        return x, y

    cx = moments["m10"] / moments["m00"]
    cy = moments["m01"] / moments["m00"]

    return float(cx), float(cy)


def create_debug_image(
    image: np.ndarray,
    contours: list[np.ndarray],
) -> np.ndarray:

    debug = image.copy()

    cv2.drawContours(
        debug,
        contours,
        -1,
        (0, 255, 0),
        2,
    )

    for index, contour in enumerate(contours, start=1):

        cx, cy = polygon_centre(contour)

        cv2.circle(
            debug,
            (int(cx), int(cy)),
            5,
            (0, 0, 255),
            -1,
        )

        cv2.putText(
            debug,
            str(index),
            (int(cx) + 8, int(cy)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (0, 0, 255),
            2,
            cv2.LINE_AA,
        )

    return debug


# ---------------------------------------------------------
# PROCESS ONE IMAGE
# ---------------------------------------------------------

def process_image(
    image_path: Path,
    mask_path: Path,
) -> None:

    image = cv2.imread(
        str(image_path),
        cv2.IMREAD_COLOR,
    )

    if image is None:
        raise ValueError(
            f"Unable to read image: {image_path}"
        )

    height, width = image.shape[:2]

    mask = load_mask(mask_path)

    if mask.shape[:2] != (height, width):
        mask = cv2.resize(
            mask,
            (width, height),
            interpolation=cv2.INTER_NEAREST,
        )

    mask = clean_mask(mask)

    contours = extract_contours(mask)

    if not contours:
        raise ValueError(
            f"No valid flower contour found: {mask_path}"
        )

    yolo_lines = []
    objects = []

    for object_id, contour in enumerate(
        contours,
        start=1,
    ):

        polygon = simplify_contour(contour)

        if len(polygon) < 3:
            continue

        normalized = normalize_polygon(
            polygon,
            width,
            height,
        )

        pixel_points = raw_polygon(
            polygon,
        )

        cx, cy = polygon_centre(
            polygon,
        )

        yolo_line = (
            "0 "
            + " ".join(
                f"{value:.6f}"
                for value in normalized
            )
        )

        yolo_lines.append(yolo_line)

        objects.append({
            "object_id": object_id,
            "class_id": 0,
            "class_name": "flower",

            "centre_px": [
                round(cx, 3),
                round(cy, 3),
            ],

            "centre_normalized": [
                round(cx / width, 6),
                round(cy / height, 6),
            ],

            "area_px": float(
                cv2.contourArea(polygon)
            ),

            "pixel_polygon": pixel_points,
            "normalized_polygon": [
                round(value, 6)
                for value in normalized
            ],
        })

    if not yolo_lines:
        raise ValueError(
            f"No usable polygons generated: {image_path}"
        )

    stem = image_path.stem

    yolo_path = (
        YOLO_OUTPUT_DIR /
        f"{stem}.txt"
    )

    json_path = (
        JSON_OUTPUT_DIR /
        f"{stem}.json"
    )

    debug_path = (
        DEBUG_OUTPUT_DIR /
        f"{stem}.jpg"
    )

    yolo_path.write_text(
        "\n".join(yolo_lines) + "\n",
        encoding="utf-8",
    )

    metadata = {
        "image": image_path.name,

        "width": width,
        "height": height,

        "object_count": len(objects),

        "objects": objects,
    }

    json_path.write_text(
        json.dumps(
            metadata,
            indent=2,
        ),
        encoding="utf-8",
    )

    debug = create_debug_image(
        image,
        contours,
    )

    cv2.imwrite(
        str(debug_path),
        debug,
    )

    print(
        f"✓ {image_path.name} "
        f"→ {len(objects)} object(s)"
    )


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main() -> None:

    ensure_directories()

    images = [
        p
        for p in IMAGE_DIR.iterdir()
        if p.suffix.lower()
        in IMAGE_EXTENSIONS
    ]

    if not images:
        print(
            f"No images found in {IMAGE_DIR}"
        )
        return

    processed = 0
    failed = 0

    for image_path in sorted(images):

        mask_path = (
            MASK_DIR /
            f"{image_path.stem}.png"
        )

        if not mask_path.exists():

            print(
                f"⚠ Missing mask: "
                f"{mask_path.name}"
            )

            failed += 1
            continue

        try:

            process_image(
                image_path,
                mask_path,
            )

            processed += 1

        except Exception as exc:

            print(
                f"✗ Failed: "
                f"{image_path.name}: {exc}"
            )

            failed += 1

    print()
    print("================================")
    print("CALYX MASK → YOLO")
    print("================================")
    print(f"Processed: {processed}")
    print(f"Failed:    {failed}")


if __name__ == "__main__":
    main()