from __future__ import annotations

from pathlib import Path

from PIL import Image


IMAGE_DIRS = [
    Path("training/dataset/images/train"),
    Path("training/dataset/images/val"),
    Path("training/dataset/images/test"),
]

LABEL_DIRS = [
    Path("training/dataset/labels/train"),
    Path("training/dataset/labels/val"),
    Path("training/dataset/labels/test"),
]

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
}


def validate_label(
    label_path: Path,
) -> list[str]:

    errors = []

    text = label_path.read_text(
        encoding="utf-8"
    ).strip()

    if not text:
        return ["empty label file"]

    for line_number, line in enumerate(
        text.splitlines(),
        start=1,
    ):

        parts = line.split()

        if len(parts) < 7:
            errors.append(
                f"line {line_number}: "
                f"polygon requires at least 3 points"
            )
            continue

        try:
            class_id = int(parts[0])

        except ValueError:
            errors.append(
                f"line {line_number}: "
                f"invalid class id"
            )
            continue

        if class_id != 0:
            errors.append(
                f"line {line_number}: "
                f"unexpected class {class_id}"
            )

        coordinates = parts[1:]

        if len(coordinates) % 2 != 0:
            errors.append(
                f"line {line_number}: "
                f"odd coordinate count"
            )
            continue

        for value in coordinates:

            try:
                number = float(value)

            except ValueError:
                errors.append(
                    f"line {line_number}: "
                    f"invalid coordinate {value}"
                )
                continue

            if not 0.0 <= number <= 1.0:
                errors.append(
                    f"line {line_number}: "
                    f"coordinate outside [0,1]"
                )

    return errors


def main() -> None:

    total_images = 0
    total_labels = 0
    failed = 0

    for image_dir, label_dir in zip(
        IMAGE_DIRS,
        LABEL_DIRS,
    ):

        if not image_dir.exists():
            continue

        if not label_dir.exists():
            print(
                f"⚠ Missing label directory: "
                f"{label_dir}"
            )
            continue

        for image_path in sorted(
            image_dir.iterdir()
        ):

            if (
                image_path.suffix.lower()
                not in IMAGE_EXTENSIONS
            ):
                continue

            total_images += 1

            label_path = (
                label_dir /
                f"{image_path.stem}.txt"
            )

            if not label_path.exists():

                print(
                    f"✗ Missing label: "
                    f"{image_path.name}"
                )

                failed += 1
                continue

            total_labels += 1

            try:

                with Image.open(image_path) as image:
                    width, height = image.size

                    if width < 64 or height < 64:
                        print(
                            f"⚠ Small image: "
                            f"{image_path}"
                        )

                errors = validate_label(
                    label_path
                )

                if errors:

                    failed += 1

                    print(
                        f"\n✗ {label_path}"
                    )

                    for error in errors:
                        print(f"  {error}")

            except Exception as exc:

                failed += 1

                print(
                    f"✗ {image_path}: {exc}"
                )

    print()
    print("================================")
    print("CALYX ANNOTATION VALIDATION")
    print("================================")
    print(f"Images: {total_images}")
    print(f"Labels: {total_labels}")
    print(f"Problems: {failed}")

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()