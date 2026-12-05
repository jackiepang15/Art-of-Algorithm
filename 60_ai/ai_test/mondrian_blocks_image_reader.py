#!/usr/bin/env python3
"""Detect Mondrian Blocks boards in a photo and report their black obstacle cells.

Usage (run from this script's directory):

    python mondrian_blocks_image_reader.py
    python mondrian_blocks_image_reader.py "Mondrian_Blocks\\67-85.jpg"
    python mondrian_blocks_image_reader.py "path\\to\\photo.jpg" --json
    python mondrian_blocks_image_reader.py "path\\to\\photo.jpg" -o "results\\boards.json"

If no image is specified, the script reads ``Mondrian_Blocks\\67-85.jpg``
relative to its own directory. An image may contain multiple cards. Puzzles
are sorted by the number printed on their cards; cards without a readable
number are included last with ``card_number`` set to ``null``. The ``--json``
option prints each puzzle's ``puzzle_index``, ``card_number``, eight-row layout,
and ``black_cells`` coordinates as JSON.
The results are also written as JSON beside the input image, using the same
filename with a ``.json`` extension. Use ``--output`` (or ``-o``) to choose a
different output file. During a normal run, the command line shows only progress
for the four main steps and per-board processing status. A warning is printed
if a card number cannot be read, but its board layout is still included. Use
``--json`` to additionally print JSON to standard output.
If the input filename contains a range such as ``67-85``, OCR readings outside
that range are ignored to help resolve ambiguous digits.

Dependencies: ``opencv-python-headless``, ``numpy``, and ``pytesseract`` (listed
in the project's requirements.txt), plus the Tesseract OCR executable. Install
Python dependencies with ``python -m pip install -r requirements.txt``. Set
``TESSERACT_CMD`` if Tesseract is not available on PATH or in a common install
location. The detector finds boards from edges and contours, corrects
perspective, reads the repeated red card labels, samples the centers of the 8x8
cells, and uses local brightness estimates to classify obstacles.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
import pytesseract
import tesserocr
from PIL import Image

# A 480px square gives each of the eight cells 60px for robust center sampling
# while keeping perspective rectification inexpensive.
CARD_SIZE = 480
# Keep the progress counter aligned with the four user-visible pipeline stages.
TOTAL_STEPS = 4
# OCR needs the card border as well as the board: the 520px board is placed with
# 120px of margin on each side so labels remain inside the 760px warped image.
CARD_WARP_SIZE = 760
# The puzzle format specifies exactly six blocked cells on every board.
BLACK_CELL_COUNT = 6
# These segmentation modes cover the observed label shapes: words, sparse text,
# single characters, and lines. They are tried in stages to avoid needless OCR.
OCR_PAGE_SEGMENTATION_MODES = {
    "7": tesserocr.PSM.SINGLE_LINE,
    "8": tesserocr.PSM.SINGLE_WORD,
    "10": tesserocr.PSM.SINGLE_CHAR,
    "11": tesserocr.PSM.SPARSE_TEXT,
    "13": tesserocr.PSM.RAW_LINE,
}


def configure_tesseract() -> None:
    """Configure Tesseract from the environment, PATH, or common install paths."""
    candidates = []
    configured = os.getenv("TESSERACT_CMD")
    if configured:
        candidates.append(configured)
    executable = shutil.which("tesseract")
    if executable:
        candidates.append(executable)
    candidates.extend(
        [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            r"D:\portable\msys64\usr\bin\tesseract.exe",
            r"D:\portable\msys64\ucrt64\bin\tesseract.exe",
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
        ]
    )
    for candidate in candidates:
        executable_path = Path(candidate).expanduser()
        if executable_path.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(executable_path)
            break
    else:
        raise RuntimeError(
            "Tesseract OCR was not found. Install Tesseract or set TESSERACT_CMD."
        )

    tessdata = Path(__file__).resolve().parent / "tessdata"
    if (tessdata / "eng.traineddata").is_file():
        os.environ.setdefault("TESSDATA_PREFIX", str(tessdata))


def create_ocr_api() -> tesserocr.PyTessBaseAPI:
    """Create a reusable OCR engine backed by the available English data."""
    data_candidates = [
        Path(__file__).resolve().parent / "tessdata",
    ]
    configured_data = os.getenv("TESSDATA_PREFIX")
    if configured_data:
        configured_path = Path(configured_data).expanduser()
        data_candidates.extend(
            [configured_path, configured_path / "tessdata"]
        )

    executable = Path(pytesseract.pytesseract.tesseract_cmd).resolve()
    data_candidates.extend(
        [
            executable.parent / "tessdata",
            executable.parent.parent / "share" / "tessdata",
        ]
    )
    tessdata_path = next(
        (
            candidate
            for candidate in data_candidates
            if (candidate / "eng.traineddata").is_file()
        ),
        None,
    )
    if tessdata_path is None:
        raise RuntimeError(
            "English Tesseract data (eng.traineddata) could not be located."
        )

    api = tesserocr.PyTessBaseAPI(path=str(tessdata_path), lang="eng")
    api.SetVariable("tessedit_char_whitelist", "0123456789")
    return api


def image_to_string(
    image: np.ndarray, config: str, api: tesserocr.PyTessBaseAPI
) -> str:
    """Recognize a digit crop using a reusable Tesseract API instance."""
    match = re.search(r"--psm\s+(\d+)", config)
    if match is None:
        raise ValueError(f"OCR page segmentation mode is missing: {config}")
    try:
        api.SetPageSegMode(OCR_PAGE_SEGMENTATION_MODES[match.group(1)])
    except KeyError as exc:
        raise ValueError(f"Unsupported OCR page segmentation mode: {config}") from exc

    api.ClearAdaptiveClassifier()
    image_array = np.asarray(image)
    if image_array.ndim == 3 and image_array.shape[2] == 3:
        image_array = cv2.cvtColor(image_array, cv2.COLOR_BGR2RGB)
    api.SetImage(Image.fromarray(np.ascontiguousarray(image_array)))
    return api.GetUTF8Text()


def report_progress(step: int, status: str) -> None:
    """Print one progress update to standard error."""
    print(f"Progress {step}/{TOTAL_STEPS}: {status}", file=sys.stderr, flush=True)


def order_corners(points: np.ndarray) -> np.ndarray:
    """Order the four corners as top-left, top-right, bottom-right, bottom-left."""
    ordered = np.zeros((4, 2), dtype=np.float32)
    sums = points.sum(axis=1)
    differences = np.diff(points, axis=1).reshape(-1)
    ordered[0] = points[np.argmin(sums)]
    ordered[2] = points[np.argmax(sums)]
    ordered[1] = points[np.argmin(differences)]
    ordered[3] = points[np.argmax(differences)]
    return ordered


def edge_support(edges: np.ndarray, corners: np.ndarray, side: int) -> float:
    """Measure how consistently an image edge supports one quadrilateral side."""
    start = corners[side]
    end = corners[(side + 1) % 4]
    direction = end - start
    length = float(np.linalg.norm(direction))
    if length <= 0:
        return 0.0
    normal = np.array([-direction[1], direction[0]]) / length
    # Skip corner junctions, which collect nearby printed marks, but sample
    # almost the full edge every ~2px. A +/-5px normal search tolerates contour
    # offsets without reaching far enough to mistake adjacent card artwork.
    positions = start + np.linspace(
        0.08, 0.92, max(2, int(length / 2))
    )[:, None] * direction
    offsets = np.arange(-5, 6, dtype=np.float32)
    samples = np.rint(
        positions[:, None, :] + offsets[None, :, None] * normal
    ).astype(np.int32)
    valid = (
        (samples[:, :, 0] >= 0)
        & (samples[:, :, 0] < edges.shape[1])
        & (samples[:, :, 1] >= 0)
        & (samples[:, :, 1] < edges.shape[0])
    )
    supported = np.zeros(valid.shape, dtype=bool)
    supported[valid] = edges[
        samples[:, :, 1][valid], samples[:, :, 0][valid]
    ] > 0
    return float(np.mean(np.any(supported, axis=1)))


def refine_board_corners(
    corners: np.ndarray, fitted_corners: np.ndarray, edges: np.ndarray
) -> np.ndarray:
    """Refit contour sides when image edges strongly support the alternatives."""
    original_support = [
        edge_support(edges, corners, side) for side in range(4)
    ]
    fitted_support = [
        edge_support(edges, fitted_corners, side) for side in range(4)
    ]
    best_support = [
        max(original, fitted)
        for original, fitted in zip(original_support, fitted_support)
    ]
    # Require consistent support on every side and a meaningful total gain
    # before replacing contour corners. The 0.7 floor allows imperfect printed
    # edges (notably board 68); the 0.3 gain prevents unsupported refits.
    if (
        min(best_support) < 0.7
        or sum(best_support) - sum(original_support) < 0.3
    ):
        return corners

    selected_sides = [
        fitted_corners if fitted > original else corners
        for original, fitted in zip(original_support, fitted_support)
    ]
    refined = []
    for corner in range(4):
        previous_side = (corner - 1) % 4
        first_start = selected_sides[previous_side][previous_side]
        first_direction = (
            selected_sides[previous_side][(previous_side + 1) % 4]
            - first_start
        )
        second_start = selected_sides[corner][corner]
        second_direction = (
            selected_sides[corner][(corner + 1) % 4] - second_start
        )
        denominator = (
            first_direction[0] * second_direction[1]
            - first_direction[1] * second_direction[0]
        )
        # Near-parallel sides have no stable intersection, so keep the original
        # corners instead of amplifying floating-point error.
        if abs(float(denominator)) < 1e-6:
            return corners
        offset = second_start - first_start
        fraction = (
            offset[0] * second_direction[1]
            - offset[1] * second_direction[0]
        ) / denominator
        refined.append(first_start + fraction * first_direction)

    refined_corners = np.asarray(refined, dtype=np.float32)
    if not cv2.isContourConvex(refined_corners.astype(np.int32).reshape(-1, 1, 2)):
        return corners
    return refined_corners


def detect_boards(image: np.ndarray) -> list[np.ndarray]:
    """Find square boards and return their corners in reading order.

    Canny edges and morphological closing help connect board outlines. Contours
    are filtered by size, aspect ratio, and rectangularity. Nested contours are
    consolidated by center position so each board is reported once.
    """
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Blur and close small print gaps for board detection; use a lighter blur
    # for corner-refinement evidence so weak board edges are not erased.
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 25, 90)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel)
    refinement_edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 25, 90)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    # Estimate board-size bounds from the shorter image dimension to reject
    # small contours such as individual cells and printed digits.
    # Boards occupy roughly 10%-38% of the shorter image dimension in the
    # supported photo sets; the lower bound also rejects individual cells.
    min_side = min(image.shape[:2]) * 0.1
    max_side = min(image.shape[:2]) * 0.38
    boards = []
    for contour in contours:
        area = cv2.contourArea(contour)
        # Allow incomplete outer contours while requiring a substantial portion
        # of the minimum plausible board area.
        if area < min_side * min_side * 0.5:
            continue

        perimeter = cv2.arcLength(contour, True)
        # A 2%-of-perimeter tolerance simplifies noisy contours without
        # discarding the board's four principal corners.
        polygon = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
        if len(polygon) == 4 and cv2.isContourConvex(polygon):
            corners = polygon.reshape(4, 2).astype(np.float32)
            fitted_corners = order_corners(
                cv2.boxPoints(cv2.minAreaRect(contour))
            )
            corners = refine_board_corners(
                order_corners(corners), fitted_corners, refinement_edges
            )
        else:
            corners = cv2.boxPoints(cv2.minAreaRect(contour))

        rect = cv2.minAreaRect(corners)
        width, height = rect[1]
        if min(width, height) <= 0:
            continue
        aspect_ratio = width / height
        if (
            min(width, height) < min_side
            or max(width, height) > max_side
            # Perspective and partial borders distort a square board; this
            # deliberately broad ratio rejects elongated non-board contours.
            or not 0.72 <= aspect_ratio <= 1.38
        ):
            continue

        rectangularity = area / (width * height)
        # Keep partially traced boards but reject contours that cover too little
        # of their minimum-area rectangle.
        if rectangularity < 0.35:
            continue
        center = np.asarray(rect[0], dtype=np.float32)
        boards.append((area, order_corners(corners), center, max(width, height)))

    if boards:
        # Partial contours inside a card can resemble smaller square boards.
        # Real cards in one photo have comparable sizes, so reject candidates
        # substantially smaller than the median detected card.
        minimum_board_size = max(
            min_side,
            # Retain candidates at least 70% of the median to remove nested
            # cell/frame contours without excluding smaller real cards.
            float(np.median([board[3] for board in boards])) * 0.7
        )
        boards = [board for board in boards if board[3] >= minimum_board_size]
        sorted_sizes = sorted((board[3] for board in boards), reverse=True)
        if len(sorted_sizes) > 1:
            size_gaps = [
                sorted_sizes[index] / sorted_sizes[index + 1]
                for index in range(len(sorted_sizes) - 1)
            ]
            largest_gap = max(range(len(size_gaps)), key=size_gaps.__getitem__)
            # A 1.4x size jump separates a distinct smaller-contour population
            # from the real cards; split at the geometric midpoint.
            if size_gaps[largest_gap] >= 1.4:
                minimum_board_size = float(
                    np.sqrt(
                        sorted_sizes[largest_gap] * sorted_sizes[largest_gap + 1]
                    )
                )
                boards = [
                    board for board in boards if board[3] >= minimum_board_size
                ]

    boards.sort(key=lambda board: board[0], reverse=True)
    unique_boards = []
    for area, corners, center, size in boards:
        if any(
            # Contours for the same card have nearly coincident centers; use a
            # fraction of board size so duplicate removal scales with the photo.
            np.linalg.norm(center - other_center) < 0.3 * min(size, other_size)
            for _, _, other_center, other_size in unique_boards
        ):
            continue
        unique_boards.append((area, corners, center, size))

    # Contour hierarchy may produce multiple candidates for one board; keep the
    # largest candidate when centers are close.
    unique_boards.sort(key=lambda board: board[2][1])
    # Group boards into rows by vertical position, then sort each row horizontally
    # to produce a stable reading order.
    # Group cards whose centers differ vertically by at most about half a board.
    row_tolerance = float(np.median([board[3] for board in unique_boards])) * 0.55
    rows = []
    for board in unique_boards:
        row_center = np.mean([item[2][1] for item in rows[-1]]) if rows else 0
        if not rows or board[2][1] - row_center > row_tolerance:
            rows.append([board])
        else:
            rows[-1].append(board)

    ordered_boards = []
    for row in rows:
        ordered_boards.extend(sorted(row, key=lambda board: board[2][0]))
    return [corners for _, corners, _, _ in ordered_boards]


def rectify_board(image: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """Rectify the board with a four-corner perspective transform."""
    destination = np.array(
        [
            [0, 0],
            [CARD_SIZE - 1, 0],
            [CARD_SIZE - 1, CARD_SIZE - 1],
            [0, CARD_SIZE - 1],
        ],
        dtype=np.float32,
    )
    transform = cv2.getPerspectiveTransform(corners, destination)
    return cv2.warpPerspective(image, transform, (CARD_SIZE, CARD_SIZE))


def read_card_number_votes(
    image: np.ndarray,
    corners: np.ndarray,
    number_range: tuple[int, int] | None = None,
    *,
    ocr_api: tesserocr.PyTessBaseAPI,
) -> Counter[int]:
    """Read the repeated two-digit number from the red labels around a card.

    The board corners are mapped into a larger square to include the card border.
    Red label components near each of the four edges are OCRed in the appropriate
    orientation. Each label contributes at most one vote, so repeated readings
    from the same label do not outweigh independent labels. Candidate resolution
    is deferred so cards can be processed independently in parallel.
    """
    # Map the board into a 520px square within the 760px warp, leaving a 120px
    # margin on each side for the repeated card-number labels.
    destination = np.array(
        [[120, 120], [640, 120], [640, 640], [120, 640]], dtype=np.float32
    )
    transform = cv2.getPerspectiveTransform(corners, destination)
    card = cv2.warpPerspective(
        image, transform, (CARD_WARP_SIZE, CARD_WARP_SIZE)
    )
    hsv = cv2.cvtColor(card, cv2.COLOR_BGR2HSV)
    # Red wraps around hue zero in HSV; saturation/value floors suppress pale
    # paper and shadows while retaining the printed red labels.
    red = (
        ((hsv[:, :, 0] < 10) | (hsv[:, :, 0] > 170))
        & (hsv[:, :, 1] > 60)
        & (hsv[:, :, 2] > 45)
    ).astype(np.uint8) * 255
    red = cv2.morphologyEx(
        red,
        cv2.MORPH_CLOSE,
        # Join small gaps within a printed label before finding its component.
        cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)),
    )
    component_count, _, stats, _ = cv2.connectedComponentsWithStats(red)
    edge_centers = {
        "top": (380, 80),
        "bottom": (380, 680),
        "left": (80, 380),
        "right": (680, 380),
    }
    votes = Counter()

    for x, y, width, height, area in stats[1:component_count]:
        # At this warp scale, these minimum component dimensions/area discard
        # specks and thin border fragments, not complete number labels.
        if area < 500 or width < 20 or height < 20:
            continue
        center = (x + width / 2, y + height / 2)
        edge, distance = min(
            (
                (name, np.hypot(center[0] - target[0], center[1] - target[1]))
                for name, target in edge_centers.items()
            ),
            key=lambda item: item[1],
        )
        # Label centers are expected within 120px of one of the four known
        # border positions; farther red marks are unrelated artwork.
        if distance > 120:
            continue

        # Include a small halo so tight component boxes do not clip glyph edges.
        padding = 8
        label = card[
            max(0, y - padding):min(CARD_WARP_SIZE, y + height + padding),
            max(0, x - padding):min(CARD_WARP_SIZE, x + width + padding),
        ]
        if edge == "top":
            orientations = [label]
        elif edge == "bottom":
            orientations = [cv2.rotate(label, cv2.ROTATE_180)]
        elif edge == "left":
            orientations = [
                cv2.rotate(label, cv2.ROTATE_90_CLOCKWISE),
                cv2.rotate(label, cv2.ROTATE_90_COUNTERCLOCKWISE),
            ]
        else:
            orientations = [
                cv2.rotate(label, cv2.ROTATE_90_CLOCKWISE),
                cv2.rotate(label, cv2.ROTATE_90_COUNTERCLOCKWISE),
            ]

        label_votes = Counter()
        # First use modes suited to a compact word or a sparse label; the
        # broader fallback below is reserved for cards without a clear vote.
        for page_segmentation_mode in (8, 11):
            candidate_votes = Counter()
            for oriented in orientations:
                for channel in (0, 1):
                    gray = cv2.resize(
                        oriented[:, :, channel],
                        None,
                        # Fourfold enlargement gives the first OCR pass enough
                        # glyph pixels without making every crop excessively large.
                        fx=4,
                        fy=4,
                        interpolation=cv2.INTER_CUBIC,
                    )
                    _, binary = cv2.threshold(
                        gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
                    )
                    text = image_to_string(
                        255 - binary,
                        config=(
                            f"--psm {page_segmentation_mode} "
                            "-c tessedit_char_whitelist=0123456789"
                        ),
                        api=ocr_api,
                    )
                    for token in re.findall(r"\d+", text):
                        candidates = (
                            [int(token)]
                            if len(token) == 2
                            else [
                                int(token[index:index + 2])
                                for index in range(len(token) - 1)
                            ]
                            if number_range is not None and len(token) > 2
                            else []
                        )
                        for candidate in candidates:
                            if (
                                number_range is None
                                or number_range[0] <= candidate <= number_range[1]
                            ):
                                candidate_votes[candidate] += 1
            if candidate_votes:
                number, count = candidate_votes.most_common(1)[0]
                if sum(value == count for value in candidate_votes.values()) == 1:
                    label_votes[number] = count
                    break
        if label_votes:
            votes[label_votes.most_common(1)[0][0]] += 1

    if not votes or max(votes.values(), default=0) <= 1:
        # Two overlapping strips per side accommodate label placement shifts
        # while limiting the fallback OCR work to the card border.
        edge_regions = {
            "top": ((300, 45, 460, 125), (300, 90, 460, 180)),
            "bottom": ((300, 635, 460, 715), (300, 580, 460, 670)),
            "left": ((45, 300, 125, 460), (90, 300, 180, 460)),
            "right": ((635, 300, 715, 460), (580, 300, 670, 460)),
        }
        for edge, regions in edge_regions.items():
            candidate_votes = Counter()
            first_label = None
            for left, top, right, bottom in regions:
                label = card[top:bottom, left:right]
                if edge == "bottom":
                    orientations = [cv2.rotate(label, cv2.ROTATE_180)]
                elif edge == "left":
                    orientations = [
                        cv2.rotate(label, cv2.ROTATE_90_CLOCKWISE),
                        cv2.rotate(label, cv2.ROTATE_90_COUNTERCLOCKWISE),
                    ]
                elif edge == "right":
                    orientations = [
                        cv2.rotate(label, cv2.ROTATE_90_COUNTERCLOCKWISE),
                        cv2.rotate(label, cv2.ROTATE_90_CLOCKWISE),
                    ]
                else:
                    orientations = [label]
                if first_label is None:
                    first_label = orientations[0]

                for oriented in orientations:
                    gray_label = cv2.resize(
                        cv2.cvtColor(oriented, cv2.COLOR_BGR2GRAY),
                        None,
                        fx=5,
                        fy=5,
                        interpolation=cv2.INTER_CUBIC,
                    )
                    # Try line, word, and raw-line segmentation because fallback
                    # strips may contain different amounts of surrounding text.
                    for page_segmentation_mode in (7, 8, 13):
                        text = image_to_string(
                            gray_label,
                            config=(
                                f"--psm {page_segmentation_mode} "
                                "-c tessedit_char_whitelist=0123456789"
                            ),
                            api=ocr_api,
                        )
                        for token in re.findall(r"\d+", text):
                            candidates = (
                                [int(token)]
                                if len(token) == 2
                                else [
                                    int(token[index:index + 2])
                                    for index in range(len(token) - 1)
                                ]
                                if number_range is not None and len(token) > 2
                                else []
                            )
                            for candidate in candidates:
                                if (
                                    number_range is None
                                    or number_range[0] <= candidate <= number_range[1]
                                ):
                                    candidate_votes[candidate] += 1

            if candidate_votes:
                number, count = candidate_votes.most_common(1)[0]
                if sum(value == count for value in candidate_votes.values()) == 1:
                    votes[number] += 1
                    continue

            label = first_label
            if label is None:
                continue
            green = cv2.resize(
                label[:, :, 1],
                None,
                # Fallback strips are smaller than the connected-label
                # crops, so enlarge them one additional factor.
                fx=5,
                fy=5,
                interpolation=cv2.INTER_CUBIC,
            )
            _, binary = cv2.threshold(
                green, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
            )
            height, width = binary.shape
            component_count, _, component_stats, _ = (
                cv2.connectedComponentsWithStats(binary, 8)
            )
            digit_components = sorted(
                (
                    (x, y, component_width, component_height)
                    for x, y, component_width, component_height, area
                    in component_stats[1:component_count]
                    if (
                                    # The height, width, area, and horizontal-center ratios
                                    # isolate two glyphs from border fragments and specks.
                        0.30 * height <= component_height <= 0.95 * height
                        and component_width <= 0.42 * width
                        and area >= 0.006 * height * width
                        and 0.16 * width
                        <= x + component_width / 2
                        <= 0.84 * width
                    )
                ),
                key=lambda component: component[0],
            )
            if len(digit_components) != 2:
                continue

            digits = []
            for x, y, digit_width, digit_height in digit_components:
                digit = binary[y:y + digit_height, x:x + digit_width]
                # Relative padding protects thin digit strokes after scaling;
                # the 10px floor keeps very small crops from touching the edge.
                padding = max(10, int(digit_height * 0.3))
                padded_digit = np.zeros(
                    (
                        digit_height + 2 * padding,
                        digit_width + 2 * padding,
                    ),
                    dtype=np.uint8,
                )
                padded_digit[
                    padding:padding + digit_height,
                    padding:padding + digit_width,
                ] = digit
                normalized_digit = cv2.resize(
                    padded_digit,
                    # Normalize glyph size/aspect consistently for single-char OCR.
                    (100, 140),
                    interpolation=cv2.INTER_CUBIC,
                )
                text = image_to_string(
                    255 - normalized_digit,
                    config=(
                        "--psm 10 "
                        "-c tessedit_char_whitelist=0123456789"
                    ),
                    api=ocr_api,
                ).strip()
                if not re.fullmatch(r"\d", text):
                    digits = []
                    break
                digits.append(text)

            if len(digits) != 2:
                continue
            number = int("".join(digits))
            if (
                number_range is None
                or number_range[0] <= number <= number_range[1]
            ):
                votes[number] += 1

    # A range in the image filename can rule out OCR readings from nearby labels.
    if number_range is not None:
        in_range_votes = Counter(
            {
                number: count
                for number, count in votes.items()
                if number_range[0] <= number <= number_range[1]
            }
        )
        if in_range_votes:
            votes = in_range_votes
    return votes


def parse_number_range(image_path: Path) -> tuple[int, int] | None:
    """Extract an optional numeric range such as ``67-85`` from the filename."""
    # Supported puzzle IDs use two or three digits; digit boundaries avoid
    # treating a longer unrelated filename number as a range endpoint.
    match = re.search(r"(?<!\d)(\d{2,3})-(\d{2,3})(?!\d)", image_path.stem)
    if not match:
        return None
    first, last = map(int, match.groups())
    return (first, last) if first <= last else (last, first)


def resolve_card_numbers(
    votes_by_board: list[Counter[int]],
    number_range: tuple[int, int] | None,
) -> list[int | None]:
    """Resolve OCR candidates and leave unreadable or ambiguous IDs unset.

    When the filename range endpoints share parity, ignore candidates with the
    opposite parity, matching the challenge's every-other-card numbering.
    """
    parity = None
    if number_range is not None and number_range[0] % 2 == number_range[1] % 2:
        parity = number_range[0] % 2

    options_by_board = []
    confidence_by_board = []
    for votes in votes_by_board:
        candidates = Counter(
            {
                number: count
                for number, count in votes.items()
                if number_range is None
                or number_range[0] <= number <= number_range[1]
                if parity is None or number % 2 == parity
            }
        )
        if not candidates:
            options_by_board.append([])
            confidence_by_board.append((0, 0))
            continue

        highest_count = max(candidates.values())
        highest = [
            number for number, count in candidates.items() if count == highest_count
        ]
        if len(highest) > 1 and parity is not None:
            same_parity = [number for number in highest if number % 2 == parity]
            if len(same_parity) == 1:
                highest = same_parity

        ordered = sorted(
            candidates,
            key=lambda number: (
                number not in highest,
                -candidates[number],
                number % 2 != parity if parity is not None else False,
                number,
            ),
        )
        remaining_counts = sorted(candidates.values(), reverse=True)
        margin = remaining_counts[0] - (
            remaining_counts[1] if len(remaining_counts) > 1 else 0
        )
        options_by_board.append(ordered)
        confidence_by_board.append((margin, highest_count))

    # Resolve stronger readings first so a weak duplicate reading can fall back
    # to its next OCR candidate instead of displacing a clearer card number.
    board_order = sorted(
        (index for index, options in enumerate(options_by_board) if options),
        key=lambda index: (
            -confidence_by_board[index][0],
            -confidence_by_board[index][1],
            index,
        ),
    )
    selected: list[int | None] = [None] * len(options_by_board)
    used_numbers: set[int] = set()
    for index in board_order:
        available = [
            number
            for number in options_by_board[index]
            if number not in used_numbers
        ]
        if not available:
            continue
        best_count = max(votes_by_board[index][number] for number in available)
        best = [
            number
            for number in available
            if votes_by_board[index][number] == best_count
        ]
        if len(best) > 1 and parity is not None:
            same_parity = [number for number in best if number % 2 == parity]
            if len(same_parity) == 1:
                best = same_parity
        if len(best) > 1:
            continue
        selected[index] = best[0]
        used_numbers.add(best[0])

    return selected


def detect_inset_grid_bounds(gray: np.ndarray) -> tuple[int, int, int, int] | None:
    """Find an inset square grid frame in a rectified board image."""
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 25, 90)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    image_height, image_width = gray.shape
    # The inset grid nearly fills the rectified board; a 70% minimum rejects
    # individual cells while allowing perspective/print-boundary variation.
    minimum_side = min(image_height, image_width) * 0.7
    candidates = []

    for contour in contours:
        if cv2.contourArea(contour) < gray.size * 0.35:
            continue
        perimeter = cv2.arcLength(contour, True)
        polygon = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
        if len(polygon) != 4 or not cv2.isContourConvex(polygon):
            continue

        x, y, width, height = cv2.boundingRect(polygon)
        if (
            min(width, height) < minimum_side
            # Keep the candidate inside the board margin and within 6% of
            # square; the 2% inset allowance tolerates a faint or clipped frame.
            or x < image_width * 0.02
            or y < image_height * 0.02
            or x + width > image_width * 0.98
            or y + height > image_height * 0.98
            or not 0.94 <= width / height <= 1.06
        ):
            continue
        candidates.append((cv2.contourArea(contour), x, y, width, height))

    if not candidates:
        return None
    _, x, y, width, height = max(candidates)
    return x, y, x + width, y + height


def extract_black_cells(board: np.ndarray) -> tuple[list[str], list[tuple[int, int]]]:
    """Sample 8x8 cell centers and return a layout and 1-based black-cell coordinates.

    Select the sampling bounds based on any remaining colored card border to
    avoid the frame and printed label. Use per-edge bounds when the colored frame
    is present on only one side. Use the median gray value from a small central
    patch in each cell to avoid grid lines. Sample the full rectified grid when
    no card border remains, detecting an inset square grid frame from its edges
    when present. Combine local brightness and tile-outline evidence to reduce
    the effect of shadows, glare, and adjacent obstacle cells. A moderately
    contrasting cell between two stronger cells in the same row or column is
    promoted to preserve continuous obstacle runs. The challenge boards have
    six blocked cells, so return the six strongest scores.
    """
    gray = cv2.cvtColor(board, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(board, cv2.COLOR_BGR2HSV)
    # The purple mask covers the frame's hue range at modest saturation/value;
    # the broader saturation mask also catches frame colors outside that range.
    purple_border = cv2.inRange(
        hsv,
        np.array([105, 35, 25], dtype=np.uint8),
        np.array([170, 255, 255], dtype=np.uint8),
    )
    saturated_border = (hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 45)
    # A saturated frame can remain even when its hue is not purple.
    # These coverage cutoffs distinguish a remaining colored card frame from
    # isolated colored print; a purple-specific test is stricter than saturation.
    if np.mean(purple_border > 0) > 0.1 or np.mean(saturated_border) > 0.2:
        left, top, right, bottom = 0.08, 0.10, 0.92, 0.90
        if np.mean(purple_border > 0) <= 0.1:
            # Inspect an 8% strip on each edge to identify a one-sided frame.
            edge_width = max(1, int(round(board.shape[1] * 0.08)))
            left_color = np.mean(saturated_border[:, :edge_width])
            right_color = np.mean(saturated_border[:, -edge_width:])
            # Require visible color and a strong side-to-side imbalance before
            # shifting bounds; balanced color is treated as a full frame.
            if max(left_color, right_color) > 0.35 and min(
                left_color, right_color
            ) < 0.35 * max(left_color, right_color):
                if left_color < right_color:
                    left, right = 0.0, 0.875
                else:
                    left, right = 0.125, 1.0

            edge_height = max(1, int(round(board.shape[0] * 0.08)))
            top_color = np.mean(saturated_border[:edge_height, :])
            bottom_color = np.mean(saturated_border[-edge_height:, :])
            if max(top_color, bottom_color) > 0.35 and min(
                top_color, bottom_color
            ) < 0.35 * max(top_color, bottom_color):
                if top_color < bottom_color:
                    top, bottom = 0.0, 0.875
                else:
                    top, bottom = 0.125, 1.0
    else:
        grid_bounds = detect_inset_grid_bounds(gray)
        if grid_bounds is None:
            left, top, right, bottom = 0.0, 0.0, 1.0, 1.0
        else:
            grid_left, grid_top, grid_right, grid_bottom = grid_bounds
            left = grid_left / gray.shape[1]
            top = grid_top / gray.shape[0]
            right = grid_right / gray.shape[1]
            bottom = grid_bottom / gray.shape[0]
    left = int(round(board.shape[1] * left))
    right = int(round(board.shape[1] * right))
    top = int(round(board.shape[0] * top))
    bottom = int(round(board.shape[0] * bottom))
    cell_width = (right - left) / 8
    cell_height = (bottom - top) / 8

    values = np.empty((8, 8), dtype=np.float32)
    outline_strengths = np.empty_like(values)
    # Use a slightly higher edge threshold for cell outlines than for board
    # detection so faint internal print remains measurable without excess noise.
    cell_edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 40, 110)
    for row in range(8):
        for column in range(8):
            center_x = left + (column + 0.5) * cell_width
            center_y = top + (row + 0.5) * cell_height
            # A central 36%-wide patch avoids grid lines and tile borders while
            # remaining large enough for a median robust to small print defects.
            half_sample = min(cell_width, cell_height) * 0.18
            x0 = max(0, int(round(center_x - half_sample)))
            x1 = min(gray.shape[1], int(round(center_x + half_sample)))
            y0 = max(0, int(round(center_y - half_sample)))
            y1 = min(gray.shape[0], int(round(center_y + half_sample)))
            values[row, column] = np.median(gray[y0:y1, x0:x1])

            # Measure the inner tile outline in a perimeter band, excluding the
            # center sample and the outer grid-line region.
            outline_half_width = cell_width * 0.39
            outline_half_height = cell_height * 0.39
            outline_x0 = max(0, int(round(center_x - outline_half_width)))
            outline_x1 = min(
                gray.shape[1], int(round(center_x + outline_half_width))
            )
            outline_y0 = max(0, int(round(center_y - outline_half_height)))
            outline_y1 = min(
                gray.shape[0], int(round(center_y + outline_half_height))
            )
            outline_x, outline_y = np.meshgrid(
                np.arange(outline_x0, outline_x1),
                np.arange(outline_y0, outline_y1),
            )
            distance_x = np.abs((outline_x - center_x) / cell_width)
            distance_y = np.abs((outline_y - center_y) / cell_height)
            outline_mask = (
                (np.maximum(distance_x, distance_y) > 0.22)
                & (np.maximum(distance_x, distance_y) < 0.39)
                & (np.minimum(distance_x, distance_y) < 0.18)
            )
            outline_strengths[row, column] = np.mean(
                cell_edges[outline_y0:outline_y1, outline_x0:outline_x1][
                    outline_mask
                ] > 0
            )

    padded = np.pad(values, 1, mode="reflect")
    local_contrast = np.empty_like(values)
    row_contrast = np.empty_like(values)
    column_contrast = np.empty_like(values)
    for row in range(8):
        for column in range(8):
            neighbors = padded[row:row + 3, column:column + 3].reshape(-1)
            local_background = np.median(np.delete(neighbors, 4))
            row_background = np.median(np.delete(values[row, :], column))
            column_background = np.median(np.delete(values[:, column], row))
            local_contrast[row, column] = local_background - values[row, column]
            row_contrast[row, column] = row_background - values[row, column]
            column_contrast[row, column] = column_background - values[row, column]

    axis_contrast = np.maximum(row_contrast, column_contrast)
    # Local contrast captures isolated dark tiles; half-weighted row/column
    # contrast adds support when shadows or neighboring tiles weaken that signal.
    obstacle_score = local_contrast + 0.5 * axis_contrast

    strongest_cells = sorted(
        (
            (float(obstacle_score[row, column]), row, column)
            for row in range(8)
            for column in range(8)
        ),
        key=lambda cell: (-cell[0], cell[1], cell[2]),
    )[:BLACK_CELL_COUNT]
    strongest_positions = {
        (row, column) for _, row, column in strongest_cells
    }
    for row in range(8):
        for column in range(8):
            if (row, column) in strongest_positions:
                continue
            opposite_pairs = []
            if (
                0 < row < 7
                and (row - 1, column) in strongest_positions
                and (row + 1, column) in strongest_positions
            ):
                opposite_pairs.append(
                    (
                        obstacle_score[row - 1, column],
                        obstacle_score[row + 1, column],
                    )
                )
            if (
                0 < column < 7
                and (row, column - 1) in strongest_positions
                and (row, column + 1) in strongest_positions
            ):
                opposite_pairs.append(
                    (
                        obstacle_score[row, column - 1],
                        obstacle_score[row, column + 1],
                    )
                )
            for first_score, second_score in opposite_pairs:
                neighbor_score = min(first_score, second_score)
                # Promote only a cell at least half as strong as the weaker
                # flanking obstacle; +1 makes a promoted run continuous in rank.
                if (
                    neighbor_score > 0
                    and obstacle_score[row, column] >= 0.5 * neighbor_score
                ):
                    obstacle_score[row, column] = max(
                        obstacle_score[row, column], neighbor_score + 1
                    )

    # A weak/missing printed inner outline is evidence for a filled tile. The
    # 0.08 cutoff and 10-point weight were regression-checked across all 84
    # boards, including the faint target outlines on boards 73 and 84.
    obstacle_score += 10.0 * (outline_strengths < 0.08)

    ranked_cells = sorted(
        (
            (float(obstacle_score[row, column]), row, column)
            for row in range(8)
            for column in range(8)
        ),
        key=lambda cell: (-cell[0], cell[1], cell[2]),
    )
    black_cells = [
        (row + 1, column + 1)
        for _, row, column in ranked_cells[:BLACK_CELL_COUNT]
    ]
    black_cells.sort()
    layout = [
        "".join(
            "#" if (row + 1, column + 1) in black_cells else "."
            for column in range(8)
        )
        for row in range(8)
    ]
    return layout, black_cells


def main() -> int:
    """Parse arguments, recognize boards, save JSON, and report progress."""
    default_image = Path(__file__).resolve().parent / "Mondrian_Blocks" / "67-85.jpg"
    parser = argparse.ArgumentParser(
        description="Detect all 8x8 Mondrian Blocks boards and their black cells."
    )
    parser.add_argument(
        "image",
        nargs="?",
        type=Path,
        default=default_image,
        help=f"input image (default: {default_image})",
    )
    parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON"
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help=(
            "JSON output file (default: same directory and filename as the input image, "
            "with a .json extension)"
        ),
    )
    args = parser.parse_args()
    output_path = (
        args.output if args.output is not None else args.image.with_suffix(".json")
    )

    # Using imdecode with fromfile supports image paths containing non-ASCII
    # characters on Windows.
    if not args.image.is_file():
        parser.error(f"image not found: {args.image}")
    if args.image.resolve() == output_path.resolve():
        parser.error("output file must not overwrite the input image")

    report_progress(1, "Loading image...")
    image_data = np.fromfile(str(args.image), dtype=np.uint8)
    image = cv2.imdecode(image_data, cv2.IMREAD_COLOR)
    if image is None:
        report_progress(1, "Failed to decode image.")
        print(f"Error: could not decode image: {args.image}", file=sys.stderr)
        return 1
    report_progress(1, "Image loaded.")

    report_progress(2, "Detecting boards...")
    detections = detect_boards(image)
    if not detections:
        report_progress(2, "No boards detected.")
        print("Error: no Mondrian Blocks boards detected.", file=sys.stderr)
        return 1
    report_progress(2, f"Detected {len(detections)} board(s).")

    try:
        configure_tesseract()
    except RuntimeError as exc:
        report_progress(3, "Tesseract OCR is unavailable.")
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    number_range = parse_number_range(args.image)
    board_results: list[
        tuple[Counter[int], list[str], list[tuple[int, int]], str | None] | None
    ] = [None] * len(detections)

    def process_board(
        index: int, corners: np.ndarray
    ) -> tuple[int, Counter[int], list[str], list[tuple[int, int]], str | None]:
        number_warning = None
        try:
            with create_ocr_api() as ocr_api:
                number_votes = read_card_number_votes(
                    image, corners, number_range, ocr_api=ocr_api
                )
        except (ValueError, RuntimeError, pytesseract.TesseractError) as exc:
            number_votes = Counter()
            number_warning = str(exc)
        board = rectify_board(image, corners)
        layout, black_cells = extract_black_cells(board)
        return index, number_votes, layout, black_cells, number_warning

    # Four workers gave the best measured throughput for this mixed OpenCV/OCR
    # workload; cap by both available CPUs and the number of detected boards.
    worker_count = min(len(detections), max(1, min(4, os.cpu_count() or 1)))
    report_progress(
        3,
        f"Processing {len(detections)} board(s) with {worker_count} workers...",
    )
    completed = 0
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [
            executor.submit(process_board, index, corners)
            for index, corners in enumerate(detections)
        ]
        for future in as_completed(futures):
            try:
                index, number_votes, layout, black_cells, number_warning = (
                    future.result()
                )
            except pytesseract.TesseractNotFoundError as exc:
                report_progress(3, "Failed to process a board.")
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            board_results[index] = (
                number_votes,
                layout,
                black_cells,
                number_warning,
            )
            completed += 1
            report_progress(
                3,
                f"Processed {completed}/{len(detections)} board(s) "
                f"(detected board {index + 1}).",
            )

    if any(result is None for result in board_results):
        report_progress(3, "Not all detected boards were processed.")
        print("Error: one or more boards were not processed.", file=sys.stderr)
        return 1
    card_numbers = resolve_card_numbers(
        [result[0] for result in board_results if result is not None],
        number_range,
    )

    puzzles = []
    for index, (card_number, result) in enumerate(
        zip(card_numbers, board_results), start=1
    ):
        if result is None:
            continue
        number_votes, layout, black_cells, number_warning = result
        if card_number is None:
            if number_warning:
                detail = number_warning
            elif not number_votes:
                detail = "no OCR candidate was available"
            else:
                detail = (
                    "OCR candidates could not be resolved within the expected "
                    f"ID pattern: {dict(number_votes)}"
                )
            print(
                f"Warning: could not recognize the card number for detected "
                f"board {index}; {detail}. The board layout will still be included.",
                file=sys.stderr,
                flush=True,
            )
        puzzles.append(
            {
                "card_number": card_number,
                "layout": layout,
                "black_cells": [list(cell) for cell in black_cells],
            }
        )
    report_progress(3, f"Recognized all {len(detections)} board(s).")

    puzzles.sort(
        key=lambda puzzle: (
            puzzle["card_number"] is None,
            puzzle["card_number"] if puzzle["card_number"] is not None else 0,
        )
    )
    for index, puzzle in enumerate(puzzles, start=1):
        puzzle["puzzle_index"] = index

    json_output = json.dumps(puzzles, ensure_ascii=False, indent=2)
    report_progress(4, f"Writing JSON to {output_path}...")
    try:
        output_path.write_text(json_output + "\n", encoding="utf-8")
    except OSError as exc:
        report_progress(4, "Failed to write JSON output.")
        print(f"Error: could not write output file {output_path}: {exc}", file=sys.stderr)
        return 1
    report_progress(4, f"JSON output saved to {output_path}.")
    report_progress(TOTAL_STEPS, "Complete.")

    if args.json:
        print(json_output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
