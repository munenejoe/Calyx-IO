from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MASK_THRESHOLD = 127
MIN_COMPONENT_AREA = 200
POLYGON_EPSILON_RATIO = 0.0025


def find_project_root() -> Path:
    """Find the CALYX root whether services live in ./backend/services or ./services."""
    script = Path(__file__).resolve()
    for candidate in script.parents:
        if (candidate / "backend" / "services" / "pose_extractor.py").is_file():
            return candidate
        if (candidate / "services" / "pose_extractor.py").is_file():
            return candidate
    # Expected layout: <project-root>/training/main.py
    return script.parents[1]


PROJECT_ROOT = find_project_root()


def resolve_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    if path.exists():
        return path.resolve()
    return (PROJECT_ROOT / path).resolve()


def load_pose_extractor():
    """
    Import the existing CV baseline from this project's service directory.
    Supports both common layouts:
      <root>/backend/services/pose_extractor.py
      <root>/services/pose_extractor.py
    """
    backend_service = PROJECT_ROOT / "backend" / "services" / "pose_extractor.py"
    direct_service = PROJECT_ROOT / "services" / "pose_extractor.py"

    if backend_service.is_file():
        sys.path.insert(0, str(PROJECT_ROOT))
        module_name = "backend.services.pose_extractor"
    elif direct_service.is_file():
        sys.path.insert(0, str(PROJECT_ROOT))
        module_name = "services.pose_extractor"
    else:
        raise FileNotFoundError(
            "Could not locate pose_extractor.py. Expected either "
            f"{backend_service} or {direct_service}. Run this script from the "
            "CALYX repository and check the training/ folder is at repository root."
        )

    module = importlib.import_module(module_name)
    return module.extract_pose_traits


def read_source_image(path: Path) -> tuple[np.ndarray, Image.Image]:
    image_bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image_bgr is None:
        raise ValueError(f"Unable to read source image: {path}")
    image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
    return image_bgr, Image.fromarray(image_rgb)


def read_and_align_mask(
    mask_path: Path,
    image_width: int,
    image_height: int,
    allow_aspect_mismatch: bool = False,
) -> tuple[np.ndarray, tuple[int, int], float]:
    """
    Resize the mask to the SOURCE PHOTO dimensions, not the other way around.
    Reject substantial aspect-ratio differences by default because resizing
    cannot correct a changed crop or shifted composition.
    """
    raw = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if raw is None:
        raise ValueError(f"Unable to read mask: {mask_path}")

    mask_height, mask_width = raw.shape[:2]
    image_ratio = image_width / image_height
    mask_ratio = mask_width / mask_height
    ratio_error = abs(mask_ratio - image_ratio) / image_ratio

    if ratio_error > 0.01 and not allow_aspect_mismatch:
        raise ValueError(
            "Mask and source image aspect ratios differ by "
            f"{ratio_error:.2%} (over 1%). This may mean Gemini changed the "
            "crop/framing, not just the resolution. Inspect/correct alignment "
            "before allowing resize. If you have verified alignment, rerun "
            "with --allow-aspect-mismatch."
        )

    if (mask_width, mask_height) == (image_width, image_height):
        resized = raw
    else:
        downscaling = mask_width >= image_width and mask_height >= image_height
        interpolation = cv2.INTER_AREA if downscaling else cv2.INTER_LINEAR
        resized = cv2.resize(
            raw,
            (image_width, image_height),
            interpolation=interpolation,
        )

    # Gemini's black/white JPEG can contain grey compression artefacts.
    # Threshold back to a binary mask after resizing.
    _, binary = cv2.threshold(
        resized, MASK_THRESHOLD, 255, cv2.THRESH_BINARY
    )
    return binary, (mask_width, mask_height), ratio_error


def find_flower_contour(mask: np.ndarray) -> tuple[np.ndarray, list[float]]:
    contours, _ = cv2.findContours(
        mask.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE
    )
    valid = [
        contour for contour in contours
        if cv2.contourArea(contour) >= MIN_COMPONENT_AREA
    ]
    if not valid:
        raise ValueError(
            "No foreground component large enough to be a flower was found. "
            "Check that the mask has a white flower on a black background."
        )

    valid.sort(key=cv2.contourArea, reverse=True)
    if len(valid) > 1:
        extra = [round(cv2.contourArea(c), 1) for c in valid[1:]]
        print(
            f"WARNING: found {len(valid)} disconnected mask components. "
            f"Only the largest is exported as one flower; secondary areas "
            f"(px²)={extra}. Review the preview if those should be included."
        )

    contour = valid[0]
    perimeter = cv2.arcLength(contour, True)
    epsilon = POLYGON_EPSILON_RATIO * perimeter
    polygon = cv2.approxPolyDP(contour, epsilon, True)

    if len(polygon) < 3:
        raise ValueError("Simplified contour has fewer than 3 points.")

    return polygon, [float(cv2.contourArea(c)) for c in valid]


def polygon_points(contour: np.ndarray) -> list[list[int]]:
    return [[int(x), int(y)] for x, y in contour.reshape(-1, 2)]


def polygon_centre(contour: np.ndarray) -> tuple[float, float]:
    moments = cv2.moments(contour)
    if abs(moments["m00"]) < 1e-8:
        points = contour.reshape(-1, 2)
        return float(points[:, 0].mean()), float(points[:, 1].mean())
    return (
        float(moments["m10"] / moments["m00"]),
        float(moments["m01"] / moments["m00"]),
    )


def mask_iou(reference: np.ndarray, prediction: np.ndarray) -> float:
    ref = reference > 0
    pred = prediction > 0
    union = int(np.logical_or(ref, pred).sum())
    if union == 0:
        return 1.0
    intersection = int(np.logical_and(ref, pred).sum())
    return intersection / union


def save_mask_preview(
    image_bgr: np.ndarray,
    manual_mask: np.ndarray,
    contour: np.ndarray,
    output_path: Path,
) -> None:
    preview = image_bgr.copy()
    foreground = manual_mask > 0
    green = np.zeros_like(preview)
    green[:, :] = (30, 180, 50)  # BGR
    tinted = cv2.addWeighted(preview, 0.68, green, 0.32, 0)
    preview[foreground] = tinted[foreground]
    cv2.drawContours(preview, [contour], -1, (0, 255, 255), 2)
    cx, cy = polygon_centre(contour)
    cv2.circle(preview, (round(cx), round(cy)), 4, (0, 0, 255), -1)
    cv2.putText(
        preview, "MASK: green tint | boundary: yellow | centre: red",
        (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), preview)


def save_cv_comparison(
    image_bgr: np.ndarray,
    manual_mask: np.ndarray,
    cv_mask: np.ndarray,
    manual_contour: np.ndarray,
    centres: list[tuple[int, int]],
    output_path: Path,
) -> float:
    if cv_mask.shape != manual_mask.shape:
        cv_mask = cv2.resize(
            cv_mask.astype(np.uint8),
            (manual_mask.shape[1], manual_mask.shape[0]),
            interpolation=cv2.INTER_NEAREST,
        )

    manual = manual_mask > 0
    predicted = cv_mask > 0
    overlap = manual & predicted
    manual_only = manual & ~predicted
    cv_only = predicted & ~manual

    preview = image_bgr.copy()

    def tint_region(mask: np.ndarray, color_bgr: tuple[int, int, int], alpha: float) -> None:
        nonlocal preview
        if not mask.any():
            return
        layer = np.zeros_like(preview)
        layer[:] = color_bgr
        blended = cv2.addWeighted(preview, 1 - alpha, layer, alpha, 0)
        preview[mask] = blended[mask]

    tint_region(manual_only, (0, 190, 0), 0.42)       # green = manual only
    tint_region(cv_only, (180, 0, 180), 0.42)        # magenta = CV only
    tint_region(overlap, (0, 210, 255), 0.30)        # yellow = overlap

    cv2.drawContours(preview, [manual_contour], -1, (0, 255, 0), 2)
    cv_contours, _ = cv2.findContours(
        cv_mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    cv2.drawContours(preview, cv_contours, -1, (255, 0, 255), 1)

    for cx, cy in centres:
        cv2.circle(preview, (cx, cy), 4, (255, 255, 0), -1)

    iou = mask_iou(manual_mask, cv_mask)
    labels = [
        f"Manual only: green | CV only: magenta | overlap: yellow | IoU={iou:.3f}",
        "Yellow dots: CV candidate centres",
    ]
    for index, label in enumerate(labels):
        cv2.putText(
            preview, label, (8, 18 + index * 18),
            cv2.FONT_HERSHEY_SIMPLEX, 0.43, (255, 255, 255), 1, cv2.LINE_AA
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(output_path), preview)
    return iou


def copy_into_dataset(
    image_path: Path,
    yolo_label_path: Path,
    split: str,
) -> tuple[Path, Path]:
    image_destination = PROJECT_ROOT / "training" / "dataset" / "images" / split / image_path.name
    label_destination = PROJECT_ROOT / "training" / "dataset" / "labels" / split / f"{image_path.stem}.txt"
    image_destination.parent.mkdir(parents=True, exist_ok=True)
    label_destination.parent.mkdir(parents=True, exist_ok=True)

    if image_destination.exists() or label_destination.exists():
        raise FileExistsError(
            f"Dataset file already exists for {image_path.stem} in split '{split}'. "
            "Rename the image or remove the old pair before retrying."
        )

    shutil.copy2(image_path, image_destination)
    shutil.copy2(yolo_label_path, label_destination)
    return image_destination, label_destination


async def run_pose_baseline(image: Image.Image) -> dict[str, Any]:
    extractor = load_pose_extractor()
    return await extractor(image)


def process_one(
    image_arg: str,
    mask_arg: str,
    allow_aspect_mismatch: bool = False,
    dataset_split: str | None = None,
) -> int:
    image_path = resolve_path(image_arg)
    mask_path = resolve_path(mask_arg)

    if not image_path.is_file():
        raise FileNotFoundError(f"Source image not found: {image_path}")
    if not mask_path.is_file():
        raise FileNotFoundError(f"Mask not found: {mask_path}")
    if image_path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported source image format: {image_path.suffix}")

    image_bgr, image_pil = read_source_image(image_path)
    height, width = image_bgr.shape[:2]

    manual_mask, mask_size, aspect_error = read_and_align_mask(
        mask_path,
        width,
        height,
        allow_aspect_mismatch=allow_aspect_mismatch,
    )
    polygon, component_areas = find_flower_contour(manual_mask)
    cx, cy = polygon_centre(polygon)
    points_px = polygon_points(polygon)
    normalized_points = [
        [round(x / width, 6), round(y / height, 6)]
        for x, y in points_px
    ]

    if len(normalized_points) < 3:
        raise ValueError("Polygon must contain at least three normalized points.")

    # One class and one labelled flower object.
    yolo_values = [
        "0",
        *[
            f"{coordinate:.6f}"
            for point in normalized_points
            for coordinate in point
        ],
    ]

    output_root = PROJECT_ROOT / "training" / "annotations" / "exports"
    yolo_dir = output_root / "yolo"
    json_dir = output_root / "json"
    debug_dir = output_root / "debug"
    masks_dir = output_root / "masks"
    for directory in (yolo_dir, json_dir, debug_dir, masks_dir):
        directory.mkdir(parents=True, exist_ok=True)

    stem = image_path.stem
    yolo_path = yolo_dir / f"{stem}.txt"
    metadata_path = json_dir / f"{stem}.json"
    resized_mask_path = masks_dir / f"{stem}.png"
    mask_preview_path = debug_dir / f"{stem}_mask_overlay.png"
    comparison_path = debug_dir / f"{stem}_cv_comparison.png"

    yolo_path.write_text(" ".join(yolo_values) + "\n", encoding="utf-8")
    cv2.imwrite(str(resized_mask_path), manual_mask)
    save_mask_preview(image_bgr, manual_mask, polygon, mask_preview_path)

    metadata: dict[str, Any] = {
        "image": image_path.name,
        "source_image_path": str(image_path),
        "source_mask_path": str(mask_path),
        "class_id": 0,
        "class_name": "flower",
        "coordinate_space": "source_image_pixels",
        "image_size": {"width": width, "height": height},
        "mask_original_size": {"width": mask_size[0], "height": mask_size[1]},
        "mask_resized_to_source": mask_size != (width, height),
        "relative_aspect_ratio_error": round(aspect_error, 6),
        "polygon_point_count": len(points_px),
        "centre_px": [round(cx, 3), round(cy, 3)],
        "centre_normalized": [round(cx / width, 6), round(cy / height, 6)],
        "area_px": round(float(cv2.contourArea(polygon)), 3),
        "pixel_polygon": points_px,
        "normalized_polygon": normalized_points,
        "other_component_areas_px": component_areas[1:],
        "annotation_source": "Gemini mask; requires human visual review",
        "baseline": None,
        "outputs": {
            "yolo_label": str(yolo_path),
            "resized_mask": str(resized_mask_path),
            "mask_overlay": str(mask_preview_path),
            "cv_comparison": str(comparison_path),
        },
    }

    print(f"Source image: {width}x{height}")
    print(f"Mask original: {mask_size[0]}x{mask_size[1]}")
    print(f"Aspect ratio error: {aspect_error:.3%}")
    print(f"YOLO polygon points: {len(points_px)}")
    print(f"YOLO label saved: {yolo_path}")
    print(f"Mask overlay saved: {mask_preview_path}")

    # Run the existing CV pose extractor on the exact same source image.
    # If imports/dependencies are not ready, keep conversion outputs and explain why.
    try:
        pose = asyncio.run(run_pose_baseline(image_pil))
        cv_mask = pose.get("global_mask")
        clusters = pose.get("clusters", [])
        centres: list[tuple[int, int]] = []
        for cluster in clusters:
            centre = cluster.get("centre")
            if isinstance(centre, (list, tuple)) and len(centre) >= 2:
                # pose_extractor stores centre in 0..1000 normalized coordinates.
                px = int(float(centre[0]) / 1000 * width)
                py = int(float(centre[1]) / 1000 * height)
                centres.append((px, py))

        iou = None
        if isinstance(cv_mask, np.ndarray):
            if cv_mask.shape != manual_mask.shape:
                cv_mask = cv2.resize(
                    cv_mask.astype(np.uint8),
                    (width, height),
                    interpolation=cv2.INTER_NEAREST,
                )
            iou = save_cv_comparison(
                image_bgr, manual_mask, cv_mask, polygon, centres, comparison_path
            )

        metadata["baseline"] = {
            "status": "ok",
            "cluster_count": int(pose.get("cluster_count", len(clusters))),
            "pose_confidence": pose.get("pose_confidence"),
            "global_mask_iou_vs_annotation": round(iou, 4) if iou is not None else None,
            "candidate_centres_px": [list(point) for point in centres],
        }
        print(f"Current CV clusters: {metadata['baseline']['cluster_count']}")
        if iou is not None:
            print(f"Current CV mask IoU vs Gemini annotation: {iou:.4f}")
        print(f"CV comparison saved: {comparison_path}")

    except Exception as exc:
        metadata["baseline"] = {
            "status": "unavailable",
            "error": f"{type(exc).__name__}: {exc}",
        }
        print(
            "\nWARNING: annotation conversion succeeded, but the existing CV "
            "service could not run.\n"
            f"Reason: {type(exc).__name__}: {exc}\n"
            "Check backend/services/pose_extractor.py and install the backend "
            "runtime dependencies in this Python environment."
        )

    metadata_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"Raw coordinate JSON saved: {metadata_path}")

    if dataset_split:
        image_destination, label_destination = copy_into_dataset(
            image_path, yolo_path, dataset_split
        )
        print(f"Copied image to: {image_destination}")
        print(f"Copied label to: {label_destination}")

    print("\nDone. Inspect the mask overlay and CV comparison before training.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Convert one Gemini flower mask to YOLO polygon + raw JSON, "
            "and compare the annotation against CALYX's current CV pose extractor."
        )
    )
    parser.add_argument("--image", required=True, help="Path to the original flower image.")
    parser.add_argument("--mask", required=True, help="Path to the black/white Gemini mask.")
    parser.add_argument(
        "--allow-aspect-mismatch",
        action="store_true",
        help="Permit resizing despite >1%% aspect-ratio difference. Use only after checking alignment.",
    )
    parser.add_argument(
        "--dataset-split",
        choices=("train", "val", "test"),
        default=None,
        help="Optional: copy the image/label into this dataset split after reviewing assignment.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        raise SystemExit(
            process_one(
                image_arg=args.image,
                mask_arg=args.mask,
                allow_aspect_mismatch=args.allow_aspect_mismatch,
                dataset_split=args.dataset_split,
            )
        )
    except (FileNotFoundError, ValueError, FileExistsError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
