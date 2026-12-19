"""Deterministic white-stripe crosswalk detector & contour-snapping tool for Job #59."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

import cv2
import numpy as np
import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PREVIEW_DIR = ROOT / "out" / "cw_preview_v2"


def detect_crosswalk_poly(bgr: np.ndarray) -> list[tuple[float, float]] | None:
    h, w = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    # White paint (low saturation, high local brightness via top-hat to handle night/shadows!)
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (135, 35)))
    white = (tophat > 28) & (hsv[:, :, 1] < 65) & (gray > 85)
    white[: int(h * 0.44), :] = False
    white[int(h * 0.78) :, :] = False  # exclude ego hood reflections

    u8 = (white.astype(np.uint8)) * 255
    # Bridge zebra-stripe gaps horizontally
    bridged = cv2.dilate(u8, cv2.getStructuringElement(cv2.MORPH_RECT, (95, 5)))
    bridged = cv2.erode(bridged, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3)))

    cnts, _ = cv2.findContours(bridged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_poly = None
    best_score = 0
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        if bw < w * 0.25 or bh < 16 or bh > h * 0.25:
            continue
        # Count periodic white-paint transitions across the middle rows
        mid_y = y + bh // 2
        row = u8[max(0, mid_y - 4) : min(h, mid_y + 5), x : x + bw].max(axis=0) > 0
        trans = int(np.sum(row[1:] != row[:-1]))
        if trans >= 8:
            # Snap convex hull directly to the actual white pixels inside (x,y,bw,bh)
            roi_pts = np.column_stack(np.where(u8[y : y + bh, x : x + bw] > 0))
            if len(roi_pts) < 30:
                continue
            pts_xy = np.column_stack([roi_pts[:, 1] + x, roi_pts[:, 0] + y]).astype(np.int32)
            hull = cv2.convexHull(pts_xy)
            approx = cv2.approxPolyDP(hull, 0.015 * cv2.arcLength(hull, True), True)
            if len(approx) >= 4 and trans * bw > best_score:
                best_score = trans * bw
                best_poly = [(float(p[0][0]), float(p[0][1])) for p in approx]
    return best_poly


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true")
    args = ap.parse_args()

    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    targets = [
        (5, "A06_b8c66e31-37045eec.jpg"),
        (7, "A08_c0deebc1-16cfa791.jpg"),
        (11, "A12_c0f978fa-9b4e623f.jpg"),
        (13, "A14_ca04d99f-c1282bb7.jpg"),
        (15, "A16_b6f77fda-33d2260f.jpg"),
    ]

    found = []
    for fidx, fname in targets:
        bgr = cv2.imread(str(DATA_DIR / fname))
        poly = detect_crosswalk_poly(bgr)
        vis = bgr.copy()
        if poly:
            cv2.polylines(vis, [np.array([[int(x), int(y)] for x, y in poly], np.int32)], True, (227, 119, 194), 3)
            found.append((fidx, fname, poly))
        cv2.imwrite(str(PREVIEW_DIR / f"{fname}.jpg"), vis)
        print(fname, "->" , len(poly) if poly else "NONE", poly)

    if args.sync and found:
        vals = dotenv_values(ROOT / ".env")
        url = vals.get("CVAT_URL") or os.environ.get("CVAT_URL", "http://localhost:8080")
        tok = vals.get("CVAT") or vals.get("CVAT_PAT") or os.environ.get("CVAT_PAT", "")
        hdrs = {"Authorization": f"Bearer {tok}"}
        labels_raw = requests.get(f"{url}/api/labels?task_id=60&page_size=50", headers=hdrs, timeout=10).json().get("results", [])
        cw_id = next(l["id"] for l in labels_raw if l["name"] == "crosswalk")
        ann = requests.get(f"{url}/api/jobs/59/annotations", headers=hdrs, timeout=15).json()
        existing_cw = [s for s in ann.get("shapes", []) if s["label_id"] == cw_id]
        if existing_cw:
            requests.patch(f"{url}/api/jobs/59/annotations?action=delete", headers=hdrs, json={"shapes": existing_cw, "tags": [], "tracks": []}, timeout=15).raise_for_status()
        to_add = [
            {
                "type": "polygon",
                "frame": fidx,
                "label_id": cw_id,
                "points": [v for pt in poly for v in pt],
                "occluded": False,
                "z_order": 0,
                "group": 0,
                "source": "manual",
                "attributes": [],
            }
            for fidx, _, poly in found
        ]
        requests.patch(f"{url}/api/jobs/59/annotations?action=create", headers=hdrs, json={"shapes": to_add, "tags": [], "tracks": []}, timeout=15).raise_for_status()
        print("Synced", len(to_add), "crosswalks to Job #59")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
