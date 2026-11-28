# CALYX mapper runner — single-image smoke test

This drop-in runner is designed to live at `<CALYX-repo-root>/training/main.py`.

It:
1. Loads the original flower photograph and Gemini's black/white mask.
2. Checks the aspect ratio and resizes the mask to the **original image's** pixel dimensions.
3. Exports one YOLO segmentation polygon and a raw-coordinate JSON sidecar.
4. Saves a mask overlay for annotation QA.
5. Runs the existing `pose_extractor.py` on the same original image when the backend service is importable, then saves a comparison image and IoU metric.
6. Optionally copies the reviewed image/label pair into `training/dataset/{images,labels}/<split>/`.

## Expected layout

```text
<CALYX repo root>/
├── backend/
│   └── services/
│       └── pose_extractor.py
└── training/
    ├── main.py
    └── annotations/
        ├── raw/
        │   ├── images/
        │   └── masks/
        └── exports/         # generated
```

The runner also supports a layout where `services/pose_extractor.py` lives directly under the project root.

## Install dependencies

Activate the Python environment you use for the backend/training scripts, then install:

```bash
python -m pip install numpy opencv-python pillow
```

The runner does not need Ultralytics just to convert/inspect one annotation. Install your training requirements (including `ultralytics` and a compatible `torch`) before invoking model training.

## Run the Daisy test

Put the original image at:

`training/annotations/raw/images/daisy.jpg`

Put the black-background/white-flower mask at:

`training/annotations/raw/masks/daisy-mask.jpeg`

From the CALYX repository root:

```bash
python training/main.py \
  --image training/annotations/raw/images/daisy.jpg \
  --mask training/annotations/raw/masks/daisy-mask.jpeg
```

The image and mask do not need the same dimensions. The mask will be resized to the photo's dimensions **only if their aspect ratios are sufficiently close**. For this provided pair, the ratio difference is about 0.04%, so the default check should pass. If the ratio differs by more than 1%, the script stops because resizing alone cannot repair changed framing/cropping.

## Outputs

```text
training/annotations/exports/
├── yolo/daisy.txt
├── json/daisy.json
├── masks/daisy.png
└── debug/
    ├── daisy_mask_overlay.png
    └── daisy_cv_comparison.png
```

`daisy.txt` uses class `0` (`flower`) and normalized polygon points for the source photo dimensions (not the enlarged mask dimensions).

`daisy.json` preserves the simplified polygon in both original-image pixel coordinates and normalized coordinates, mask resize metadata, and the CV baseline metrics.

In the comparison preview:
- green = pixels present only in the Gemini annotation;
- magenta = pixels present only in the OpenCV mask;
- yellow = overlap;
- yellow dots = candidate centres reported by the current pose extractor.

The IoU is a baseline comparison, **not** a species-identification score. Visually inspect the overlay; a good aspect-ratio match doesn't prove the mask was perfectly aligned.

## Optional: copy into a dataset split

Only do this after deciding which split this source flower belongs to:

```bash
python training/main.py \
  --image training/annotations/raw/images/daisy.jpg \
  --mask training/annotations/raw/masks/daisy-mask.jpeg \
  --dataset-split train
```

This copies the source image into `training/dataset/images/train/` and the generated label into `training/dataset/labels/train/`. Do not place images of the same anchor species/flower identity across train and validation/test splits.

## Notes

- The first segmentation class is only `flower`; do not add `stamen` and `pistil` yet.
- The script treats the mask as one flower object and exports the largest connected foreground component. If Gemini's mask contains multiple disconnected large pieces, inspect the warning and preview before accepting it.
- This runner does not ingest annotations into Supabase. Ingestion should follow after masks and model outputs have been validated.
