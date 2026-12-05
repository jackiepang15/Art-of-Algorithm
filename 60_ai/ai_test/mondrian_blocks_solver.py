#!/usr/bin/env python3
"""Solve Mondrian Blocks puzzles from a JSON file.

The input JSON may be produced by ``mondrian_blocks_image_reader.py``.  It
must contain an array of puzzle objects with either an eight-row ``layout``
or a ``black_cells`` list.  Obstacles in ``layout`` are represented by ``#``.
Coordinates in ``black_cells`` are one-based (row, column).
Puzzles are solved and written in ascending ``card_number`` order; puzzles
without a numeric card number are placed at the end.

Usage:

    python mondrian_blocks_solver.py "Mondrian_Blocks\\68-86.json"
    python mondrian_blocks_solver.py "Mondrian_Blocks\\68-86.json" --limit 5
    python mondrian_blocks_solver.py "Mondrian_Blocks\\68-86.json" --all-solutions
    python mondrian_blocks_solver.py "path\\to\\puzzles.json" --output "path\\to\\solutions.json"

The default outputs are ``<input-name>_solutions.json`` and
``<input-name>_solutions.html`` in the input directory.  The HTML file displays
colored 8x8 boards with row and column numbers around the grid.  Each piece
family uses numbered labels (for example Y1/Y2), and every piece boundary is
drawn with a thick line.  There are no grid lines inside individual pieces.
Each solution contains the original puzzle metadata, a complete 8x8 grid,
and the one-based placement of every piece. The search precomputes placement
bitmasks indexed by both cells and pieces, applies minimum-remaining-values
branching across both constraint types, prunes connected empty regions that
cannot be assigned exact subsets of remaining piece areas, and memoizes failed
states.

Piece set:
    B: 4x3 blue; W: 5x2, w: 4x2, n: 3x2 white;
    R: 3x3, r: 2x2 red; Y: 5x1, y: 4x1 yellow.
"""

import argparse
from collections import Counter
from functools import lru_cache
import json
import sys
from html import escape
from pathlib import Path
from typing import Iterable


BOARD_SIZE = 8
PIECE_COLORS = {
    "B": "#4f76b8",  # blue
    "W": "#f7f7f7",  # white
    "w": "#f7f7f7",  # white
    "n": "#f7f7f7",  # white
    "R": "#d85a5a",  # red
    "r": "#d85a5a",  # red
    "Y": "#f1cf50",  # yellow
    "y": "#f1cf50",  # yellow
    "X": "#343434",  # obstacle
}
PIECE_LABELS = {
    "B": "B1",
    "W": "W1",
    "w": "W2",
    "n": "W3",
    "R": "R1",
    "r": "R2",
    "Y": "Y1",
    "y": "Y2",
}
PIECES = [
    ("B", 4, 3),  # blue 4x3
    ("W", 5, 2),  # white 5x2
    ("w", 4, 2),  # white 4x2
    ("n", 3, 2),  # white 3x2
    ("R", 3, 3),  # red 3x3
    ("r", 2, 2),  # red 2x2
    ("Y", 5, 1),  # yellow 5x1
    ("y", 4, 1),  # yellow 4x1
]
FULL_BOARD_MASK = (1 << (BOARD_SIZE * BOARD_SIZE)) - 1
LEFT_EDGE_MASK = sum(1 << (row * BOARD_SIZE) for row in range(BOARD_SIZE))
RIGHT_EDGE_MASK = sum(
    1 << (row * BOARD_SIZE + BOARD_SIZE - 1) for row in range(BOARD_SIZE)
)


def build_placement_indexes() -> tuple[
    list[list[tuple[int, int, int, int, int, int]]],
    list[list[tuple[int, int, int, int, int, int]]],
]:
    """Precompute placements indexed both by covered cell and by piece."""
    placements_by_cell: list[list[tuple[int, int, int, int, int, int]]] = [
        [] for _ in range(BOARD_SIZE * BOARD_SIZE)
    ]
    placements_by_piece: list[list[tuple[int, int, int, int, int, int]]] = [
        [] for _ in PIECES
    ]
    for piece_index, (_, height, width) in enumerate(PIECES):
        orientations = [(height, width)]
        if height != width:
            orientations.append((width, height))
        for piece_height, piece_width in orientations:
            for row in range(BOARD_SIZE - piece_height + 1):
                for column in range(BOARD_SIZE - piece_width + 1):
                    mask = 0
                    for dy in range(piece_height):
                        for dx in range(piece_width):
                            cell = (row + dy) * BOARD_SIZE + column + dx
                            mask |= 1 << cell
                    placement = (
                        piece_index,
                        mask,
                        row,
                        column,
                        piece_height,
                        piece_width,
                    )
                    placements_by_piece[piece_index].append(placement)
                    remaining = mask
                    while remaining:
                        bit = remaining & -remaining
                        cell = bit.bit_length() - 1
                        placements_by_cell[cell].append(placement)
                        remaining ^= bit
    return placements_by_cell, placements_by_piece


PLACEMENTS_BY_CELL, PLACEMENTS_BY_PIECE = build_placement_indexes()


def build_remaining_area_sums() -> list[set[int]]:
    """Precompute area sums achievable for each set of remaining pieces."""
    area_sums = []
    for used_pieces in range(1 << len(PIECES)):
        sums = {0}
        for piece_index, (_, height, width) in enumerate(PIECES):
            if not used_pieces & (1 << piece_index):
                area = height * width
                sums.update(value + area for value in tuple(sums))
        area_sums.append(sums)
    return area_sums


REMAINING_AREA_SUMS = build_remaining_area_sums()
PIECE_AREA_SUM_BY_MASK = [
    sum(
        height * width
        for piece_index, (_, height, width) in enumerate(PIECES)
        if mask & (1 << piece_index)
    )
    for mask in range(1 << len(PIECES))
]


@lru_cache(maxsize=8192)
def components_match_remaining_pieces(
    component_areas: tuple[int, ...],
    remaining_pieces: int,
) -> bool:
    """Check whether connected empty regions can be partitioned by piece area."""
    if not component_areas:
        return remaining_pieces == 0

    target_area = component_areas[0]
    subset = remaining_pieces
    while subset:
        if (
            PIECE_AREA_SUM_BY_MASK[subset] == target_area
            and components_match_remaining_pieces(
                component_areas[1:],
                remaining_pieces ^ subset,
            )
        ):
            return True
        subset = (subset - 1) & remaining_pieces
    return False


def extract_obstacles(puzzle: dict) -> set[tuple[int, int]]:
    """Read obstacles from ``black_cells`` or fall back to ``layout``."""
    obstacles: set[tuple[int, int]] = set()
    black_cells = puzzle.get("black_cells")
    if isinstance(black_cells, list):
        for cell in black_cells:
            if (
                isinstance(cell, list)
                and len(cell) == 2
                and isinstance(cell[0], int)
                and isinstance(cell[1], int)
            ):
                row, column = cell
                if 1 <= row <= BOARD_SIZE and 1 <= column <= BOARD_SIZE:
                    obstacles.add((row - 1, column - 1))

    if obstacles:
        return obstacles

    layout = puzzle.get("layout")
    if not isinstance(layout, list) or len(layout) != BOARD_SIZE:
        raise ValueError("puzzle must contain an 8-row layout or valid black_cells")
    for row, line in enumerate(layout):
        if not isinstance(line, str) or len(line) != BOARD_SIZE:
            raise ValueError("each layout row must be a string of exactly 8 characters")
        for column, value in enumerate(line):
            if value == "#":
                obstacles.add((row, column))
    return obstacles


def solve_puzzle(
    obstacles: set[tuple[int, int]],
    limit: int,
) -> tuple[list[list[list[str]]], list[list[dict]], list[list[dict]], dict[str, int]]:
    """Solve with bitmasks, exact-cover MRV, and connected-area pruning."""
    grids: list[list[list[str]]] = []
    placements: list[list[dict]] = []
    current_placements: list[tuple[int, int, int, int, int]] = []
    current_decisions: list[dict] = []
    decision_traces: list[list[dict]] = []
    stats = {
        "visited_states": 0,
        "placement_attempts": 0,
        "component_area_prunes": 0,
        "dead_ends": 0,
        "memo_hits": 0,
    }
    occupied_mask = sum(
        1 << (row * BOARD_SIZE + column)
        for row, column in obstacles
    )
    all_pieces_mask = (1 << len(PIECES)) - 1
    failed_states: set[tuple[int, int]] = set()

    def components_fit(occupied: int, used_pieces: int) -> bool:
        """Check that each connected empty region gets a disjoint piece subset."""
        free = FULL_BOARD_MASK ^ occupied
        achievable_areas = REMAINING_AREA_SUMS[used_pieces]
        component_areas = []
        while free:
            component = free & -free
            frontier = component
            while frontier:
                neighbors = (
                    ((frontier & ~LEFT_EDGE_MASK) >> 1)
                    | ((frontier & ~RIGHT_EDGE_MASK) << 1)
                    | (frontier >> BOARD_SIZE)
                    | ((frontier << BOARD_SIZE) & FULL_BOARD_MASK)
                )
                frontier = neighbors & free & ~component
                component |= frontier
            area = component.bit_count()
            if area not in achievable_areas:
                return False
            component_areas.append(area)
            free &= ~component
        return components_match_remaining_pieces(
            tuple(sorted(component_areas)),
            all_pieces_mask ^ used_pieces,
        )

    def has_zero_constraint(occupied: int, used_pieces: int) -> bool:
        """Detect an uncovered cell or unused piece with no legal placement."""
        for cell, cell_placements in enumerate(PLACEMENTS_BY_CELL):
            if occupied & (1 << cell):
                continue
            if not any(
                not used_pieces & (1 << placement[0])
                and not placement[1] & occupied
                for placement in cell_placements
            ):
                return True
        for piece_index, piece_placements in enumerate(PLACEMENTS_BY_PIECE):
            if used_pieces & (1 << piece_index):
                continue
            if not any(
                not placement[1] & occupied
                for placement in piece_placements
            ):
                return True
        return False

    def save_solution() -> None:
        board = [["." for _ in range(BOARD_SIZE)] for _ in range(BOARD_SIZE)]
        for row, column in obstacles:
            board[row][column] = "X"

        solution_placements = []
        for piece_index, row, column, height, width in current_placements:
            name = PIECES[piece_index][0]
            for dy in range(height):
                for dx in range(width):
                    board[row + dy][column + dx] = name
            solution_placements.append(
                {
                    "piece": name,
                    "height": height,
                    "width": width,
                    "row": row + 1,
                    "column": column + 1,
                }
            )
        grids.append(board)
        placements.append(solution_placements)
        decision_traces.append([decision.copy() for decision in current_decisions])

    def search(occupied: int, used_pieces: int) -> bool:
        stats["visited_states"] += 1
        if limit and len(grids) >= limit:
            return True
        state = (occupied, used_pieces)
        if state in failed_states:
            stats["memo_hits"] += 1
            return False

        if used_pieces == all_pieces_mask:
            save_solution()
            return True
        if not components_fit(occupied, used_pieces):
            stats["component_area_prunes"] += 1
            failed_states.add(state)
            return False

        best_options = None
        best_constraint_type = ""
        best_constraint_index = -1

        for cell in range(BOARD_SIZE * BOARD_SIZE):
            cell_mask = 1 << cell
            if occupied & cell_mask:
                continue

            options = []
            for placement in PLACEMENTS_BY_CELL[cell]:
                piece_index, shape_mask = placement[:2]
                if used_pieces & (1 << piece_index):
                    continue
                if shape_mask & occupied:
                    continue
                options.append(placement)
                if best_options is not None and len(options) >= len(best_options):
                    break

            if not options:
                stats["dead_ends"] += 1
                failed_states.add(state)
                return False
            if best_options is None or len(options) < len(best_options):
                best_options = options
                best_constraint_type = "cell"
                best_constraint_index = cell

            if best_options is not None and len(best_options) == 1:
                if has_zero_constraint(occupied, used_pieces):
                    stats["dead_ends"] += 1
                    failed_states.add(state)
                    return False
                break

        if best_options is None or len(best_options) > 1:
            for piece_index, piece_options in enumerate(PLACEMENTS_BY_PIECE):
                if used_pieces & (1 << piece_index):
                    continue
                options = []
                for placement in piece_options:
                    if placement[1] & occupied:
                        continue
                    options.append(placement)
                    if (
                        best_options is not None
                        and len(options) >= len(best_options)
                    ):
                        break
                if not options:
                    stats["dead_ends"] += 1
                    failed_states.add(state)
                    return False
                if best_options is None or len(options) < len(best_options):
                    best_options = options
                    best_constraint_type = "piece"
                    best_constraint_index = piece_index
                if len(best_options) == 1:
                    if has_zero_constraint(occupied, used_pieces):
                        stats["dead_ends"] += 1
                        failed_states.add(state)
                        return False
                    break

        if best_options is None:
            stats["dead_ends"] += 1
            failed_states.add(state)
            return False

        found_solution = False
        for placement in best_options:
            piece_index, shape_mask, row, column, height, width = placement
            stats["placement_attempts"] += 1
            current_placements.append(
                (piece_index, row, column, height, width)
            )
            current_decisions.append(
                {
                    "constraint_type": best_constraint_type,
                    "constraint_piece": (
                        PIECES[best_constraint_index][0]
                        if best_constraint_type == "piece"
                        else None
                    ),
                    "cell_row": (
                        best_constraint_index // BOARD_SIZE + 1
                        if best_constraint_type == "cell"
                        else None
                    ),
                    "cell_column": (
                        best_constraint_index % BOARD_SIZE + 1
                        if best_constraint_type == "cell"
                        else None
                    ),
                    "candidate_count": len(best_options),
                    "piece": PIECES[piece_index][0],
                    "piece_row": row + 1,
                    "piece_column": column + 1,
                    "height": height,
                    "width": width,
                }
            )
            if search(occupied | shape_mask, used_pieces | (1 << piece_index)):
                found_solution = True
            current_decisions.pop()
            current_placements.pop()
            if limit and len(grids) >= limit:
                return True

        if not found_solution:
            failed_states.add(state)
        return found_solution

    search(occupied_mask, 0)
    return grids, placements, decision_traces, stats


def default_output_path(input_path: Path) -> Path:
    """Build ``<stem>_solutions.json`` beside the input JSON."""
    return input_path.with_name(f"{input_path.stem}_solutions.json")


def default_html_output_path(input_path: Path) -> Path:
    """Build ``<stem>_solutions.html`` beside the input JSON."""
    return input_path.with_name(f"{input_path.stem}_solutions.html")


def load_puzzles(input_path: Path) -> list[dict]:
    """Load, validate, and sort puzzle objects by card number."""
    try:
        with input_path.open("r", encoding="utf-8") as source:
            data = json.load(source)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"could not read input file {input_path}: {exc}") from exc

    if not isinstance(data, list):
        raise ValueError("input JSON must be an array of puzzle objects")
    if not all(isinstance(puzzle, dict) for puzzle in data):
        raise ValueError("every item in the input JSON must be an object")

    def card_order(puzzle: dict) -> tuple[int, int | float]:
        card_number = puzzle.get("card_number")
        if isinstance(card_number, (int, float)) and not isinstance(card_number, bool):
            return 0, card_number
        return 1, 0

    return sorted(data, key=card_order)


def format_grid(grid: Iterable[Iterable[str]]) -> list[str]:
    """Convert a character grid to the familiar layout string format."""
    return ["".join(row) for row in grid]


def label_placements(placements: list[dict]) -> list[dict]:
    """Add family-specific labels such as Y1/Y2 to piece placements."""
    labeled = []
    for placement in placements:
        piece = placement["piece"]
        labeled.append({**placement, "label": PIECE_LABELS[piece]})
    return labeled


def render_numbered_board(
    grid: list[str],
    placements: list[dict] | None = None,
) -> str:
    """Render an 8x8 solution grid with row and column numbers around it."""
    labels: dict[tuple[int, int], str] = {}
    if placements:
        for placement in label_placements(placements):
            label = placement["label"]
            row = placement["row"]
            column = placement["column"]
            for dy in range(placement["height"]):
                for dx in range(placement["width"]):
                    labels[(row - 1 + dy, column - 1 + dx)] = label

    corner = '<div class="axis corner"></div>'
    top = (
        corner
        + "".join(f'<div class="axis">{column}</div>' for column in range(1, 9))
        + corner
    )
    rows = [top]
    for row_index, line in enumerate(grid):
        row_number = row_index + 1
        rows.append(f'<div class="axis">{row_number}</div>')
        for column_index, piece in enumerate(line):
            color = PIECE_COLORS.get(piece, "#ffffff")
            text = labels.get((row_index, column_index), piece)
            if piece == "X":
                text = ""
            elif piece == ".":
                text = ""

            border_classes = []
            if piece != "X":
                if row_index == 0 or grid[row_index - 1][column_index] != piece:
                    border_classes.append("piece-top")
                if row_index == BOARD_SIZE - 1 or grid[row_index + 1][column_index] != piece:
                    border_classes.append("piece-bottom")
                if column_index == 0 or line[column_index - 1] != piece:
                    border_classes.append("piece-left")
                if column_index == BOARD_SIZE - 1 or line[column_index + 1] != piece:
                    border_classes.append("piece-right")
            else:
                border_classes.append("obstacle")

            class_attribute = "cell " + " ".join(border_classes)
            rows.append(
                f'<div class="{class_attribute}" '
                f' style="background:{color}" '
                f'title="Row {row_index + 1}, Column {column_index + 1}: '
                f'{escape(piece)}">'
                f'<span>{escape(text)}</span></div>'
            )
        rows.append(f'<div class="axis">{row_number}</div>')
    bottom = (
        corner
        + "".join(f'<div class="axis">{column}</div>' for column in range(1, 9))
        + corner
    )
    rows.append(bottom)
    return (
        '<div class="numbered-board" role="img" '
        'aria-label="8 by 8 Mondrian Blocks board">'
        + "".join(rows)
        + "</div>"
    )


def render_obstacle_grid(puzzle: dict) -> list[str]:
    """Render the original obstacle layout when no solution is available."""
    try:
        obstacles = extract_obstacles(puzzle)
    except ValueError:
        obstacles = set()
    grid = [["." for _ in range(BOARD_SIZE)] for _ in range(BOARD_SIZE)]
    for row, column in obstacles:
        grid[row][column] = "X"
    return ["".join(row) for row in grid]


def select_core_breakthroughs(decision_trace: list[dict]) -> list[dict]:
    """Keep the first puzzle-specific forced moves from the successful path."""
    forced = [
        decision for decision in decision_trace
        if decision["candidate_count"] == 1
    ]
    if forced:
        return [decision.copy() for decision in forced[:3]]
    if not decision_trace:
        return []
    minimum = min(decision["candidate_count"] for decision in decision_trace)
    return [
        next(
            decision for decision in decision_trace
            if decision["candidate_count"] == minimum
        ).copy()
    ]


def placement_summary(breakthroughs: list[dict], language: str = "en") -> list[str]:
    """Describe only the puzzle-specific constrained choices in a solution."""
    summaries = []
    for decision in breakthroughs:
        piece_label = PIECE_LABELS[decision["piece"]]
        placement = (
            f"{piece_label} at row {decision['piece_row']}, column "
            f"{decision['piece_column']} ({decision['height']}x{decision['width']})"
        )
        if language == "zh":
            placement = (
                f"{piece_label} 放在第 {decision['piece_row']} 行、第 "
                f"{decision['piece_column']} 列（{decision['height']}×"
                f"{decision['width']}）"
            )
            if decision["constraint_type"] == "cell":
                pivot = (
                    f"第 {decision['cell_row']} 行、第 "
                    f"{decision['cell_column']} 列"
                )
                if decision["candidate_count"] == 1:
                    summaries.append(
                        f"突破点：{pivot} 仅有一种合法覆盖，强制采用{placement}。"
                    )
                else:
                    summaries.append(
                        f"突破点：{pivot} 只有 {decision['candidate_count']} 种合法覆盖；"
                        f"本解选择{placement}。"
                    )
            elif decision["candidate_count"] == 1:
                summaries.append(
                    f"突破点：{piece_label} 在当前棋盘上仅剩一种可行位置，"
                    f"即{placement}。"
                )
            else:
                summaries.append(
                    f"突破点：{piece_label} 仅剩 {decision['candidate_count']} 个可行位置；"
                    f"本解选择{placement}。"
                )
            continue

        if decision["constraint_type"] == "cell":
            pivot = (
                f"cell ({decision['cell_row']}, {decision['cell_column']})"
            )
            if decision["candidate_count"] == 1:
                summaries.append(
                    f"Breakthrough: {pivot} had only one legal cover: {placement}."
                )
            else:
                summaries.append(
                    f"Breakthrough: {pivot} had {decision['candidate_count']} legal "
                    f"covers; this solution uses {placement}."
                )
        elif decision["candidate_count"] == 1:
            summaries.append(
                f"Breakthrough: {piece_label} had only one legal placement "
                f"remaining: {placement}."
            )
        else:
            summaries.append(
                f"Breakthrough: {piece_label} had {decision['candidate_count']} "
                f"legal placements; this solution uses {placement}."
            )
    return summaries


def overall_summary(document: dict, language: str = "en") -> dict:
    """Aggregate puzzle-specific breakthrough records into a concise summary."""
    puzzles = document["puzzles"]
    solved = sum(puzzle["status"] == "solved" for puzzle in puzzles)
    unsolved = document["puzzle_count"] - solved
    decisions = [
        decision
        for puzzle in puzzles
        for solution in puzzle.get("solutions", [])
        for decision in solution.get("core_breakthroughs", [])
    ]
    forced = [
        decision for decision in decisions
        if decision["candidate_count"] == 1
    ]
    if forced:
        selected = forced
        forced_puzzle_count = sum(
            any(
                decision["candidate_count"] == 1
                for solution in puzzle.get("solutions", [])
                for decision in solution.get("core_breakthroughs", [])
            )
            for puzzle in puzzles
        )
    else:
        minimum_candidates = min(
            (decision["candidate_count"] for decision in decisions),
            default=None,
        )
        selected = [
            decision for decision in decisions
            if decision["candidate_count"] == minimum_candidates
        ]
        forced_puzzle_count = 0

    piece_counts = Counter(
        PIECE_LABELS[decision["piece"]]
        for decision in selected
    )
    constraint_counts = Counter(
        decision["constraint_type"] for decision in selected
    )
    cell_counts = Counter(
        (decision["cell_row"], decision["cell_column"])
        for decision in selected
        if decision["constraint_type"] == "cell"
    )

    if forced:
        piece_label, piece_count = piece_counts.most_common(1)[0]
        constraint_type, constraint_count = constraint_counts.most_common(1)[0]
        if constraint_type == "cell" and cell_counts:
            (row, column), pivot_count = cell_counts.most_common(1)[0]
            pivot_summary = (
                f"最常出现的受限格为第 {row} 行、第 {column} 列"
                f"（{pivot_count} 次）。"
                if language == "zh"
                else f"The most frequent constrained cell was ({row}, {column}) "
                f"({pivot_count} times)."
            )
        else:
            pivot_summary = (
                f"最常由积木约束触发（{constraint_count} 次）。"
                if language == "zh"
                else f"Piece constraints were the most frequent pivot "
                f"({constraint_count} times)."
            )
        if language == "zh":
            breakthroughs = [
                f"记录了 {len(forced)} 个候选数为 1 的强制落点，涉及 "
                f"{forced_puzzle_count} 道已解题。",
                f"最常被唯一候选锁定的积木是 {piece_label}（{piece_count} 次）。",
                pivot_summary,
            ]
        else:
            breakthroughs = [
                f"The puzzle-specific summaries recorded {len(forced)} forced "
                f"placements with one candidate, across {forced_puzzle_count} solved puzzles.",
                f"{piece_label} was the most frequently forced piece "
                f"({piece_count} recorded placements).",
                pivot_summary,
            ]
    elif selected:
        piece_label, piece_count = piece_counts.most_common(1)[0]
        if language == "zh":
            breakthroughs = [
                "核心突破点中没有候选数为 1 的强制落点。",
                f"最受限的分支涉及 {piece_label}（{piece_count} 次记录）。",
            ]
        else:
            breakthroughs = [
                "No forced placement with a single candidate appeared in the core summaries.",
                f"The tightest recorded choices most often involved {piece_label} "
                f"({piece_count} summaries).",
            ]
    else:
        breakthroughs = [
            "尚无已求解题目的核心突破点可供汇总。"
            if language == "zh"
            else "There are no solved-puzzle breakthrough records to aggregate."
        ]

    if language == "zh":
        return {
            "title": "整体求解思路",
            "key_breakthroughs": breakthroughs,
            "status": f"共 {document['puzzle_count']} 题，已找到 {solved} 题的解法；{unsolved} 题未找到解法。",
        }
    return {
        "title": "Overall Solving Strategy",
        "key_breakthroughs": breakthroughs,
        "status": f"{solved} of {document['puzzle_count']} puzzles solved; {unsolved} had no solution found.",
    }


def render_language_section(document: dict, language: str) -> str:
    """Render one complete language-specific report section."""
    is_chinese = language == "zh"
    section_id = "report-zh" if is_chinese else "report-en"
    heading = "蒙德里安积木解答" if is_chinese else "Mondrian Blocks Solutions"
    piece_names = (
        [
            ("B1 - 蓝色 4×3", PIECE_COLORS["B"]),
            ("W1 - 白色 5×2", PIECE_COLORS["W"]),
            ("W2 - 白色 4×2", PIECE_COLORS["W"]),
            ("W3 - 白色 3×2", PIECE_COLORS["W"]),
            ("R1 - 红色 3×3", PIECE_COLORS["R"]),
            ("R2 - 红色 2×2", PIECE_COLORS["R"]),
            ("Y1 - 黄色 5×1", PIECE_COLORS["Y"]),
            ("Y2 - 黄色 4×1", PIECE_COLORS["Y"]),
            ("X - 障碍物", PIECE_COLORS["X"]),
        ]
        if is_chinese
        else [
            ("B1 - Blue 4x3", PIECE_COLORS["B"]),
            ("W1 - White 5x2", PIECE_COLORS["W"]),
            ("W2 - White 4x2", PIECE_COLORS["W"]),
            ("W3 - White 3x2", PIECE_COLORS["W"]),
            ("R1 - Red 3x3", PIECE_COLORS["R"]),
            ("R2 - Red 2x2", PIECE_COLORS["R"]),
            ("Y1 - Yellow 5x1", PIECE_COLORS["Y"]),
            ("Y2 - Yellow 4x1", PIECE_COLORS["Y"]),
            ("X - Obstacle", PIECE_COLORS["X"]),
        ]
    )
    legend = "".join(
        '<span class="legend-item">'
        f'<span class="swatch" style="background:{color}"></span>'
        f"{escape(name)}</span>"
        for name, color in piece_names
    )

    puzzle_cards = []

    for puzzle in document["puzzles"]:
        card_number = puzzle.get("card_number")
        puzzle_index = puzzle["puzzle_index"]
        if card_number is not None:
            title = f"第 {card_number} 题" if is_chinese else f"Card {card_number}"
        else:
            title = f"题目 {puzzle_index}" if is_chinese else f"Puzzle {puzzle_index}"
        status = puzzle["status"]
        if is_chinese:
            status_text = {
                "solved": f"{puzzle['solution_count']} 个解法",
                "unsolved": "未找到解法",
                "area_mismatch": "面积不匹配",
                "invalid": "题目数据无效",
            }.get(status, escape(status))
            solution_heading = "解法"
            board_heading = "棋盘"
            summary_heading = "核心突破点"
        else:
            status_text = {
                "solved": f"{puzzle['solution_count']} solution(s)",
                "unsolved": "No solution found",
                "area_mismatch": "Area mismatch",
                "invalid": "Invalid puzzle",
            }.get(status, escape(status))
            solution_heading = "Solution"
            board_heading = "Board"
            summary_heading = "Core breakthroughs"

        boards = []
        solutions = puzzle["solutions"]
        if solutions:
            for solution_index, solution in enumerate(solutions, start=1):
                if len(solutions) > 1:
                    board_title = (
                        f"解法 {solution_index}"
                        if is_chinese
                        else f"Solution {solution_index}"
                    )
                else:
                    board_title = solution_heading
                summary_points = solution.get(
                    "core_summary_zh" if is_chinese else "core_summary",
                    placement_summary(
                        solution.get("core_breakthroughs", []),
                        language,
                    ),
                )
                boards.append(
                    f'<section class="solution">'
                    f'<h3>{escape(board_title)}</h3>'
                    f'{render_numbered_board(solution["grid"], solution["placements"])}'
                    f'<div class="core-summary"><strong>{summary_heading}</strong><ul>'
                    + "".join(
                        f"<li>{escape(point)}</li>"
                        for point in summary_points
                    )
                    + "</ul></div></section>"
                )
        else:
            obstacle_grid = puzzle.get("obstacle_grid")
            if not obstacle_grid:
                obstacle_grid = ["........"] * BOARD_SIZE
            no_solution_note = (
                "以 6 个障碍格为锚点，检查剩余 58 格能否由积木恰好覆盖。"
                if is_chinese
                else "Use the six obstacle cells as anchors, then verify whether "
                "the remaining 58 cells admit an exact piece tiling."
            )
            boards.append(
                f'<section class="solution"><h3>{board_heading}</h3>'
                f'{render_numbered_board(obstacle_grid)}'
                f'<div class="core-summary"><strong>{summary_heading}</strong>'
                f'<p>{escape(no_solution_note)}</p></div>'
                '</section>'
            )

        puzzle_cards.append(
            '<article class="puzzle-card">'
            f'<header><h2>{escape(title)}</h2>'
            f'<span class="status {escape(status)}">{escape(status_text)}</span></header>'
            f'<div class="solutions">{"".join(boards)}</div>'
            "</article>"
        )

    overall = overall_summary(document, language)
    overall_breakthroughs = "".join(
        f"<li>{escape(point)}</li>"
        for point in overall["key_breakthroughs"]
    )
    search_stats = document.get("search_stats", {})
    if search_stats:
        search_stats_text = (
            f"搜索统计：遍历状态 {search_stats.get('visited_states', 0)}，"
            f"摆放尝试 {search_stats.get('placement_attempts', 0)}，"
            f"连通区剪枝 {search_stats.get('component_area_prunes', 0)}。"
            if is_chinese
            else (
                f"Search stats: {search_stats.get('visited_states', 0)} states "
                f"visited, {search_stats.get('placement_attempts', 0)} placement "
                f"attempts, and {search_stats.get('component_area_prunes', 0)} "
                "component-area prunes."
            )
        )
        search_stats_section = (
            f'<p class="search-stats">{escape(search_stats_text)}</p>'
        )
    else:
        search_stats_section = ""
    overall_section = (
        '<section class="overall-summary">'
        f'<h2>{escape(overall["title"])}</h2>'
        f'<p class="overall-status">{escape(overall["status"])}</p>'
        f'{search_stats_section}'
        f'<h3>{"关键突破点" if is_chinese else "Key breakthroughs"}</h3>'
        f'<ul>{overall_breakthroughs}</ul>'
        '</section>'
    )
    puzzle_count_text = (
        f"共 {document['puzzle_count']} 道题" if is_chinese
        else f"{document['puzzle_count']} puzzle(s)"
    )
    return (
        f'<section id="{section_id}" class="language-section" lang="{language}">'
        f"<h1>{heading}</h1>"
        f'<p class="subtitle">{puzzle_count_text}</p>'
        f'<div class="legend">{legend}</div>'
        f'{overall_section}'
        f'<div class="puzzle-grid">{"".join(puzzle_cards)}</div>'
        '</section>'
    )


def render_html(document: dict) -> str:
    """Create a self-contained bilingual HTML report, Chinese first."""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        "<meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>蒙德里安积木解答 / Mondrian Blocks Solutions</title>\n"
        "<style>\n"
        "body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#edf0f5;"
        "color:#20242a}.page{max-width:1600px;margin:auto;padding:24px}"
        "h1{margin:0 0 8px}.subtitle{color:#606770;margin:0 0 18px}"
        ".legend{display:flex;flex-wrap:wrap;gap:14px;margin-bottom:18px;"
        "padding:10px 12px;background:white;border-radius:8px}"
        ".legend-item{display:inline-flex;align-items:center;gap:6px}"
        ".swatch{display:inline-block;width:18px;height:18px;border:1px solid #555}"
        ".solutions{display:flex;flex-wrap:wrap;gap:24px}"
        ".puzzle-grid{display:grid;grid-template-columns:1fr;gap:18px}"
        ".puzzle-card{background:white;border-radius:10px;padding:16px;"
        "margin:0 0 18px;box-shadow:0 2px 8px rgba(0,0,0,.08)}"
        ".language-divider{border:0;border-top:3px solid #bbc2cb;margin:36px 0}"
        ".puzzle-card header{display:flex;align-items:center;justify-content:space-between;"
        "gap:12px;margin-bottom:12px}.puzzle-card h2{margin:0}"
        ".solution h3{margin:0 0 8px;font-size:16px}"
        ".solution{max-width:520px}"
        ".core-summary{max-width:504px;margin-top:10px;padding:10px 12px;"
        "background:#f5f7fa;border-left:3px solid #6d7785;font-size:13px}"
        ".core-summary ul{margin:6px 0 0;padding-left:20px}"
        ".core-summary li{margin:3px 0}"
        ".overall-summary{background:white;border-radius:10px;padding:16px;"
        "margin-bottom:18px;box-shadow:0 2px 8px rgba(0,0,0,.08)}"
        ".overall-summary h2,.overall-summary h3{margin-top:0}"
        ".overall-status{font-weight:700;color:#4e5966}"
        ".status{border-radius:999px;padding:5px 9px;font-size:13px;"
        "background:#dfe5ec}.status.solved{background:#d7ead8}"
        ".status.unsolved,.status.area_mismatch,.status.invalid{background:#f1d3d3}"
        ".numbered-board{display:grid;grid-template-columns:28px repeat(8,56px) 28px;"
        "grid-template-rows:28px repeat(8,56px) 28px;"
        "border:4px solid #202020;border-radius:3px;background:#f4f4f4;"
        "overflow:hidden;width:max-content}"
        ".cell{box-sizing:border-box;border:0;display:flex;align-items:center;"
        "justify-content:center;font-weight:700;font-size:18px;color:#222}"
        ".cell.piece-top{border-top:2px solid #202020}"
        ".cell.piece-bottom{border-bottom:2px solid #202020}"
        ".cell.piece-left{border-left:2px solid #202020}"
        ".cell.piece-right{border-right:2px solid #202020}"
        ".cell.obstacle{border:0}"
        ".axis{display:flex;align-items:center;justify-content:center;"
        "font-size:14px;font-weight:700;color:#333;background:#f4f4f4}"
        "@media(min-width:1180px){.puzzle-grid{grid-template-columns:"
        "repeat(2,minmax(520px,1fr))}}"
        "@media(max-width:700px){.page{padding:12px}"
        ".numbered-board{grid-template-columns:22px repeat(8,42px) 22px;"
        "grid-template-rows:22px repeat(8,42px) 22px}"
        ".cell{font-size:14px}.axis{font-size:12px}}"
        "@page{size:A4 portrait;margin:8mm}"
        "@media print{"
        "*,*::before,*::after{-webkit-print-color-adjust:exact!important;"
        "print-color-adjust:exact!important;color-adjust:exact!important}"
        "html,body{background:#fff!important}"
        ".page{max-width:none;padding:0}"
        ".puzzle-grid{display:block;column-count:2;column-gap:6px;"
        "column-fill:auto}"
        ".solutions{display:block}"
        ".puzzle-card{display:inline-block;vertical-align:top;width:100%;"
        "box-sizing:border-box;padding:5px;margin:0 0 4px;"
        "break-inside:avoid;break-inside:avoid-page;page-break-inside:avoid;"
        "box-shadow:none;border:1px solid #bbb}"
        ".solution,.numbered-board{max-width:none;break-inside:avoid;"
        "page-break-inside:avoid}"
        ".puzzle-card header{margin-bottom:3px;gap:4px}"
        ".puzzle-card h2{font-size:11px}"
        ".status{font-size:8px;padding:2px 5px}"
        ".solution h3{font-size:9px;margin:0 0 2px}"
        ".core-summary{max-width:none;margin-top:3px;padding:3px 5px;"
        "font-size:8px;line-height:1.1}"
        ".core-summary ul{margin:2px 0 0;padding-left:12px}"
        ".core-summary li{margin:1px 0}"
        ".numbered-board{grid-template-columns:16px repeat(8,30px) 16px;"
        "grid-template-rows:16px repeat(8,30px) 16px}"
        ".cell{font-size:9px}.axis{font-size:8px}"
        ".overall-summary{break-inside:avoid;page-break-inside:avoid;"
        "box-shadow:none;border:1px solid #bbb}"
        ".language-divider{break-before:page;page-break-before:always;"
        "border:0;margin:0}"
        "}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        '<main class="page">\n'
        + render_language_section(document, "zh")
        + '<hr class="language-divider">'
        + render_language_section(document, "en")
        + "\n</main>\n</body>\n</html>\n"
    )


def solve_all(puzzles: list[dict], limit: int) -> dict:
    """Solve every puzzle and build the JSON result document."""
    results = []
    total_stats = {
        "visited_states": 0,
        "placement_attempts": 0,
        "component_area_prunes": 0,
        "dead_ends": 0,
        "memo_hits": 0,
    }
    for puzzle_index, puzzle in enumerate(puzzles, start=1):
        try:
            obstacles = extract_obstacles(puzzle)
        except ValueError as exc:
            results.append(
                {
                    "card_number": puzzle.get("card_number"),
                    "puzzle_index": puzzle.get("puzzle_index", puzzle_index),
                    "status": "invalid",
                    "error": str(exc),
                    "solution_count": 0,
                    "solutions": [],
                    "obstacle_grid": ["........"] * BOARD_SIZE,
                }
            )
            continue

        free_area = BOARD_SIZE * BOARD_SIZE - len(obstacles)
        piece_area = sum(height * width for _, height, width in PIECES)
        if free_area != piece_area:
            results.append(
                {
                    "card_number": puzzle.get("card_number"),
                    "puzzle_index": puzzle.get("puzzle_index", puzzle_index),
                    "status": "area_mismatch",
                    "error": (
                        f"board has {free_area} free cells, but pieces occupy "
                        f"{piece_area} cells"
                    ),
                    "solution_count": 0,
                    "solutions": [],
                    "obstacle_grid": ["".join("X" if (row, column) in obstacles else "." for column in range(BOARD_SIZE)) for row in range(BOARD_SIZE)],
                }
            )
            continue

        grids, placements, traces, search_stats = solve_puzzle(obstacles, limit)
        for key in total_stats:
            total_stats[key] += search_stats[key]
        solutions = []
        for grid, solution_placements, trace in zip(grids, placements, traces):
            breakthroughs = select_core_breakthroughs(trace)
            solutions.append(
                {
                "grid": format_grid(grid),
                "placements": label_placements(solution_placements),
                "decision_trace": trace,
                "core_breakthroughs": breakthroughs,
                "core_summary": placement_summary(breakthroughs, "en"),
                "core_summary_zh": placement_summary(breakthroughs, "zh"),
                }
            )
        results.append(
            {
                "card_number": puzzle.get("card_number"),
                "puzzle_index": puzzle.get("puzzle_index", puzzle_index),
                "status": "solved" if solutions else "unsolved",
                "solution_count": len(solutions),
                "solutions": solutions,
                "search_stats": search_stats,
                "obstacle_grid": ["".join("X" if (row, column) in obstacles else "." for column in range(BOARD_SIZE)) for row in range(BOARD_SIZE)],
            }
        )
    summary = overall_summary(
        {"puzzle_count": len(puzzles), "puzzles": results}
    )
    return {
        "board_size": 8,
        "pieces": [
            {"piece": name, "height": height, "width": width}
            for name, height, width in PIECES
        ],
        "puzzle_count": len(puzzles),
        "search_stats": total_stats,
        "overall_summary": {
            "title": summary["title"],
            "key_breakthroughs": summary["key_breakthroughs"],
            "status": summary["status"],
        },
        "puzzles": results,
    }


def build_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Solve all Mondrian Blocks puzzles in an input JSON file."
    )
    parser.add_argument(
        "json_file",
        type=Path,
        help="input JSON file containing puzzle layouts",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="output JSON file (default: <input-name>_solutions.json)",
    )
    parser.add_argument(
        "--html-output",
        type=Path,
        default=None,
        help="output HTML file (default: <input-name>_solutions.html)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=1,
        help="maximum solutions to find per puzzle (default: 1)",
    )
    parser.add_argument(
        "--all-solutions",
        action="store_true",
        help="find every solution for every puzzle",
    )
    return parser


def main() -> int:
    """Parse arguments, solve the puzzles, and write the JSON result."""
    parser = build_parser()
    args = parser.parse_args()
    input_path = args.json_file.expanduser().resolve()
    if not input_path.is_file():
        parser.error(f"input JSON file not found: {input_path}")

    if args.limit < 0:
        parser.error("--limit must be zero or a positive integer")
    limit = 0 if args.all_solutions else args.limit
    if not args.all_solutions and limit == 0:
        limit = 1

    output_path = (
        args.output.expanduser().resolve()
        if args.output is not None
        else default_output_path(input_path)
    )
    if input_path == output_path:
        parser.error("output file must not overwrite the input JSON")
    html_output_path = (
        args.html_output.expanduser().resolve()
        if args.html_output is not None
        else (
            output_path.with_suffix(".html")
            if args.output is not None
            else default_html_output_path(input_path)
        )
    )
    if input_path == html_output_path:
        parser.error("HTML output file must not overwrite the input JSON")
    if output_path == html_output_path:
        parser.error("JSON and HTML output files must use different paths")

    try:
        puzzles = load_puzzles(input_path)
        document = solve_all(puzzles, limit)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        html_output_path.parent.mkdir(parents=True, exist_ok=True)
        html_output_path.write_text(render_html(document), encoding="utf-8")
    except OSError as exc:
        print(f"Error: could not write output files: {exc}", file=sys.stderr)
        return 1

    solved = sum(
        puzzle["status"] == "solved"
        for puzzle in document["puzzles"]
    )
    print(
        f"Solved {solved}/{document['puzzle_count']} puzzles. "
        f"JSON written to {output_path}; HTML written to {html_output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
