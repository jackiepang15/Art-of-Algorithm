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
``<input-name>_solutions.html`` in the input directory.  The HTML file shows
colored 8x8 boards with numbered rows and columns.  For every puzzle it also
lists the placement order of the pieces, the cumulative number of search
paths attempted before each piece's final position was fixed, and a
per-piece breakthrough explanation following that same order.

Search strategy (ordered by impact):

1. Propagation-first branching: for every candidate placement the child
   state is screened with connected-region checks (area subset sums, piece
   shape fit, disjoint piece-subset assignment, black/white parity of each
   region) and zero-domain checks for cells and pieces.  Candidates that can
   never complete are rejected before they become a search path.
2. Exact surviving-candidate MRV: each branch entity (open cell or unused
   piece) is ranked by the number of *surviving* candidate placements after
   propagation, not by the raw count.
3. Lookahead screening and ordering: every candidate is followed through its
   forced placements, then one bounded branching level at the open frontier.
   Candidates whose lookahead proves a contradiction are skipped; candidates
   whose lookahead reaches a full placement set are tried first; the others
   are ordered by forced-chain length, then by the exact minimum surviving
   domain of the child, then by contact score and piece area.
4. Failed states are memoized; unique candidates are propagated immediately.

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
COMPONENT_ASSIGNMENT_CHECKS = 0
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
EVEN_CELL_MASK = sum(
    1 << (row * BOARD_SIZE + column)
    for row in range(BOARD_SIZE)
    for column in range(BOARD_SIZE)
    if (row + column) % 2 == 0
)

ORTHOGONAL_NEIGHBOR_MASKS = []
BOARD_EDGE_SIDES = []
for _cell in range(BOARD_SIZE * BOARD_SIZE):
    _row, _column = divmod(_cell, BOARD_SIZE)
    _neighbors = 0
    for _neighbor_row, _neighbor_column in (
        (_row - 1, _column),
        (_row + 1, _column),
        (_row, _column - 1),
        (_row, _column + 1),
    ):
        if 0 <= _neighbor_row < BOARD_SIZE and 0 <= _neighbor_column < BOARD_SIZE:
            _neighbors |= 1 << (_neighbor_row * BOARD_SIZE + _neighbor_column)
    ORTHOGONAL_NEIGHBOR_MASKS.append(_neighbors)
    BOARD_EDGE_SIDES.append(4 - _neighbors.bit_count())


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

PLACEMENT_PERIMETER_MASK: dict[int, int] = {}
PLACEMENT_BORDER_CONTACT: dict[int, int] = {}
for _placements in PLACEMENTS_BY_PIECE:
    for _, _mask, _row, _column, _height, _width in _placements:
        _perimeter = 0
        _cells = _mask
        while _cells:
            _bit = _cells & -_cells
            _perimeter |= ORTHOGONAL_NEIGHBOR_MASKS[_bit.bit_length() - 1]
            _cells ^= _bit
        PLACEMENT_PERIMETER_MASK[_mask] = _perimeter & ~_mask
        _border = 0
        if _row == 0:
            _border += _width
        if _row + _height == BOARD_SIZE:
            _border += _width
        if _column == 0:
            _border += _height
        if _column + _width == BOARD_SIZE:
            _border += _height
        PLACEMENT_BORDER_CONTACT[_mask] = _border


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
_piece_subsets_by_area: dict[int, list[int]] = {}
for _piece_mask, _piece_area in enumerate(PIECE_AREA_SUM_BY_MASK):
    if _piece_mask:
        _piece_subsets_by_area.setdefault(_piece_area, []).append(_piece_mask)
PIECE_SUBSETS_BY_AREA: dict[int, tuple[int, ...]] = {
    area: tuple(masks)
    for area, masks in _piece_subsets_by_area.items()
}


def build_piece_diff_options() -> list[frozenset[int]]:
    """Precompute black/white difference options for each piece subset.

    A rectangle cancels its checkerboard difference unless both sides are
    odd; only 3x3 and 5x1 pieces contribute +-1, all others contribute 0.
    """
    options = []
    for mask in range(1 << len(PIECES)):
        values = {0}
        for piece_index, (_, height, width) in enumerate(PIECES):
            if (
                mask & (1 << piece_index)
                and height % 2 == 1
                and width % 2 == 1
            ):
                values = {
                    value + delta for value in values for delta in (-1, 1)
                }
        options.append(frozenset(values))
    return options


PIECE_DIFF_OPTIONS = build_piece_diff_options()


@lru_cache(maxsize=8192)
def components_match_remaining_pieces(
    component_piece_options: tuple[tuple[int, ...], ...],
    remaining_pieces: int,
) -> bool:
    """Use subset DP to assign disjoint pieces to all empty components."""
    global COMPONENT_ASSIGNMENT_CHECKS
    COMPONENT_ASSIGNMENT_CHECKS += 1
    if not component_piece_options:
        return remaining_pieces == 0

    reachable_piece_masks = {0}
    for piece_options in component_piece_options:
        next_reachable_piece_masks = set()
        for assigned_pieces in reachable_piece_masks:
            for subset in piece_options:
                if assigned_pieces & subset:
                    continue
                next_reachable_piece_masks.add(assigned_pieces | subset)
        if not next_reachable_piece_masks:
            return False
        reachable_piece_masks = next_reachable_piece_masks
    return remaining_pieces in reachable_piece_masks


def free_component_areas(occupied: int) -> list[int]:
    """Return the areas of the connected free-cell components, largest first."""
    free = FULL_BOARD_MASK ^ occupied
    areas = []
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
        areas.append(component.bit_count())
        free &= ~component
    return sorted(areas, reverse=True)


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
) -> tuple[
    list[list[list[str]]],
    list[list[dict]],
    list[list[dict]],
    list[int],
    dict[str, int],
]:
    """Solve with propagation-screened MRV branching and lookahead ordering."""
    grids: list[list[list[str]]] = []
    solution_placements: list[list[dict]] = []
    decision_traces: list[list[dict]] = []
    solution_attempt_totals: list[int] = []
    current_placements: list[tuple[int, int, int, int, int]] = []
    current_decisions: list[dict] = []
    assignment_checks_before = COMPONENT_ASSIGNMENT_CHECKS
    stats = {
        "visited_states": 0,
        "placement_attempts": 0,
        "candidates_rejected": 0,
        "component_area_prunes": 0,
        "component_piece_prunes": 0,
        "zero_prunes": 0,
        "dead_ends": 0,
        "memo_hits": 0,
        "component_assignment_checks": 0,
        "lookahead_prunes": 0,
        "lookahead_solved": 0,
    }
    occupied_mask = sum(
        1 << (row * BOARD_SIZE + column)
        for row, column in obstacles
    )
    obstacle_mask = occupied_mask
    all_pieces_mask = (1 << len(PIECES)) - 1
    failed_states: set[tuple[int, int]] = set()
    component_cache: dict[tuple[int, int], bool] = {}
    zero_cache: dict[tuple[int, int], bool] = {}
    surviving_domain_cache: dict[
        tuple[int, int], tuple[int, tuple | None, list]
    ] = {}

    def compute_component_feasible(occupied: int, used_pieces: int) -> bool:
        """Check that every empty component admits an exact piece-subset fit."""
        free = FULL_BOARD_MASK ^ occupied
        achievable_areas = REMAINING_AREA_SUMS[used_pieces]
        remaining_pieces = all_pieces_mask ^ used_pieces
        component_piece_options = []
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
                stats["component_area_prunes"] += 1
                return False
            eligible_pieces = 0
            for piece_index, piece_placements in enumerate(PLACEMENTS_BY_PIECE):
                piece_bit = 1 << piece_index
                if not remaining_pieces & piece_bit:
                    continue
                if any(
                    placement[1] & component == placement[1]
                    for placement in piece_placements
                ):
                    eligible_pieces |= piece_bit
            if not eligible_pieces:
                stats["component_piece_prunes"] += 1
                return False
            parity_difference = (
                2 * (component & EVEN_CELL_MASK).bit_count() - area
            )
            piece_options = tuple(
                subset
                for subset in PIECE_SUBSETS_BY_AREA.get(area, ())
                if subset & remaining_pieces == subset
                and subset & eligible_pieces == subset
                and parity_difference in PIECE_DIFF_OPTIONS[subset]
            )
            if not piece_options:
                stats["component_piece_prunes"] += 1
                return False
            component_piece_options.append(piece_options)
            free &= ~component
        if not components_match_remaining_pieces(
            tuple(sorted(component_piece_options, key=len)),
            remaining_pieces,
        ):
            stats["component_piece_prunes"] += 1
            return False
        return True

    def component_feasible(occupied: int, used_pieces: int) -> bool:
        key = (occupied, used_pieces)
        cached = component_cache.get(key)
        if cached is not None:
            return cached
        result = compute_component_feasible(occupied, used_pieces)
        component_cache[key] = result
        return result

    def compute_zero_constraint(occupied: int, used_pieces: int) -> bool:
        """Detect an uncovered cell or unused piece with no legal placement."""
        free = FULL_BOARD_MASK ^ occupied
        while free:
            bit = free & -free
            cell = bit.bit_length() - 1
            free ^= bit
            covered = False
            for placement in PLACEMENTS_BY_CELL[cell]:
                if used_pieces & (1 << placement[0]):
                    continue
                if placement[1] & occupied:
                    continue
                covered = True
                break
            if not covered:
                stats["zero_prunes"] += 1
                return True
        for piece_index in range(len(PIECES)):
            if used_pieces & (1 << piece_index):
                continue
            placeable = False
            for placement in PLACEMENTS_BY_PIECE[piece_index]:
                if not placement[1] & occupied:
                    placeable = True
                    break
            if not placeable:
                stats["zero_prunes"] += 1
                return True
        return False

    def zero_constraint(occupied: int, used_pieces: int) -> bool:
        key = (occupied, used_pieces)
        cached = zero_cache.get(key)
        if cached is not None:
            return cached
        result = compute_zero_constraint(occupied, used_pieces)
        zero_cache[key] = result
        return result

    def cell_environment(cell: int, occupied: int) -> dict[str, int]:
        """Describe nearby blockers and board edges for a constrained cell."""
        neighbors_mask = ORTHOGONAL_NEIGHBOR_MASKS[cell]
        blocked_neighbors = (occupied & neighbors_mask).bit_count()
        return {
            "blocked_neighbors": blocked_neighbors,
            "obstacle_neighbors": (obstacle_mask & neighbors_mask).bit_count(),
            "free_neighbors": (
                neighbors_mask.bit_count() - blocked_neighbors
            ),
            "board_edge_sides": BOARD_EDGE_SIDES[cell],
        }

    def cell_priority(cell: int, occupied: int) -> tuple[int, int, int, int]:
        """Prefer cells narrowed by obstacles, placed pieces, and board edges."""
        environment = cell_environment(cell, occupied)
        return (
            environment["blocked_neighbors"],
            environment["obstacle_neighbors"],
            environment["board_edge_sides"],
            -cell,
        )

    def placement_contact(placement: tuple[int, int, int, int, int, int], occupied: int) -> int:
        mask = placement[1]
        return (
            (PLACEMENT_PERIMETER_MASK[mask] & occupied).bit_count()
            + PLACEMENT_BORDER_CONTACT[mask]
        )

    def child_surviving_domains(
        occupied: int, used_pieces: int
    ) -> tuple[int, tuple | None, list]:
        """Minimum surviving domain of the child after one propagation step.

        Returns (minimum domain, unique placement when forced, and the
        surviving placements of the minimum-domain entity).
        """
        cache_key = (occupied, used_pieces)
        cached = surviving_domain_cache.get(cache_key)
        if cached is not None:
            return cached
        best = BOARD_SIZE * BOARD_SIZE * 3
        forced = None
        best_options: list = []
        free_cells = FULL_BOARD_MASK ^ occupied
        while free_cells:
            bit = free_cells & -free_cells
            cell = bit.bit_length() - 1
            free_cells ^= bit
            survivors = []
            for placement in PLACEMENTS_BY_CELL[cell]:
                piece_index = placement[0]
                if used_pieces & (1 << piece_index):
                    continue
                if placement[1] & occupied:
                    continue
                child_occupied = occupied | placement[1]
                child_used = used_pieces | (1 << piece_index)
                if not component_feasible(child_occupied, child_used):
                    continue
                if (
                    child_used != all_pieces_mask
                    and zero_constraint(child_occupied, child_used)
                ):
                    continue
                survivors.append(placement)
            if len(survivors) < best:
                best = len(survivors)
                best_options = survivors
                if best == 0:
                    surviving_domain_cache[cache_key] = (0, None, [])
                    return (0, None, [])
            if len(survivors) == 1 and forced is None:
                forced = survivors[0]
        for piece_index in range(len(PIECES)):
            if used_pieces & (1 << piece_index):
                continue
            survivors = []
            for placement in PLACEMENTS_BY_PIECE[piece_index]:
                if placement[1] & occupied:
                    continue
                child_occupied = occupied | placement[1]
                child_used = used_pieces | (1 << piece_index)
                if not component_feasible(child_occupied, child_used):
                    continue
                if (
                    child_used != all_pieces_mask
                    and zero_constraint(child_occupied, child_used)
                ):
                    continue
                survivors.append(placement)
            if len(survivors) < best:
                best = len(survivors)
                best_options = survivors
                if best == 0:
                    surviving_domain_cache[cache_key] = (0, None, [])
                    return (0, None, [])
            if len(survivors) == 1 and forced is None:
                forced = survivors[0]
        surviving_domain_cache[cache_key] = (best, forced, best_options)
        return best, forced, best_options

    def probe_deep(
        occupied: int,
        used_pieces: int,
        max_steps: int = 8,
        branch_limit: int = 8,
    ) -> tuple[str, int]:
        """Follow forced placements, then one bounded branching frontier."""
        steps = 0
        while True:
            if used_pieces == all_pieces_mask:
                return ("solved", steps)
            if not component_feasible(occupied, used_pieces):
                return ("dead", steps)
            if zero_constraint(occupied, used_pieces):
                return ("dead", steps)
            best, forced, best_options = child_surviving_domains(
                occupied, used_pieces
            )
            if best == 0:
                return ("dead", steps)
            if forced is not None and steps < max_steps:
                occupied |= forced[1]
                used_pieces |= 1 << forced[0]
                steps += 1
                continue
            if branch_limit and 1 < best <= branch_limit and best_options:
                outcomes = []
                for option in best_options:
                    outcome, _ = probe_deep(
                        occupied | option[1],
                        used_pieces | (1 << option[0]),
                        max_steps,
                        0,
                    )
                    outcomes.append(outcome)
                if "solved" in outcomes:
                    return ("solved", steps)
                if all(outcome == "dead" for outcome in outcomes):
                    return ("dead", steps)
            return ("open", steps)

    def order_candidates(
        options: list[tuple[int, int, int, int, int, int]],
        occupied: int,
        used_pieces: int,
    ) -> tuple[
        list[tuple[int, int, int, int, int, int]],
        int,
        dict[tuple[int, int, int, int, int, int], tuple[str, int]],
    ]:
        """Screen candidates by lookahead, then rank by chain length and LCV."""
        if len(options) == 1:
            return options, 0, {}
        scored = []
        annotations: dict[
            tuple[int, int, int, int, int, int], tuple[str, int]
        ] = {}
        lookahead_dead = 0
        for index, placement in enumerate(options):
            piece_index = placement[0]
            area = PIECES[piece_index][1] * PIECES[piece_index][2]
            child_occupied = occupied | placement[1]
            child_used = used_pieces | (1 << piece_index)
            child_min, _, _ = child_surviving_domains(
                child_occupied, child_used
            )
            status, chain_steps = probe_deep(child_occupied, child_used)
            if status == "dead":
                stats["lookahead_prunes"] += 1
                lookahead_dead += 1
                continue
            if status == "solved":
                stats["lookahead_solved"] += 1
            annotations[placement] = (status, chain_steps)
            key = (
                0 if status == "solved" else 1,
                -chain_steps,
                -child_min,
                -placement_contact(placement, occupied),
                -area,
                index,
            )
            scored.append((key, placement))
        scored.sort(key=lambda item: item[0])
        return [placement for _, placement in scored], lookahead_dead, annotations

    def save_solution() -> None:
        board = [["." for _ in range(BOARD_SIZE)] for _ in range(BOARD_SIZE)]
        for row, column in obstacles:
            board[row][column] = "X"

        placements = []
        for piece_index, row, column, height, width in current_placements:
            name = PIECES[piece_index][0]
            for dy in range(height):
                for dx in range(width):
                    board[row + dy][column + dx] = name
            placements.append(
                {
                    "piece": name,
                    "height": height,
                    "width": width,
                    "row": row + 1,
                    "column": column + 1,
                }
            )
        grids.append(board)
        solution_placements.append(placements)
        decision_traces.append(
            [decision.copy() for decision in current_decisions]
        )
        solution_attempt_totals.append(stats["placement_attempts"])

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
        if not component_feasible(occupied, used_pieces):
            failed_states.add(state)
            return False

        feasibility_cache: dict[tuple[int, int], bool] = {}

        def child_feasible(placement: tuple[int, int, int, int, int, int]) -> bool:
            piece_index = placement[0]
            child_used = used_pieces | (1 << piece_index)
            child_occupied = occupied | placement[1]
            key = (child_occupied, child_used)
            cached = feasibility_cache.get(key)
            if cached is not None:
                return cached
            result = (
                key not in failed_states
                and component_feasible(child_occupied, child_used)
            )
            if result and child_used != all_pieces_mask:
                result = not zero_constraint(child_occupied, child_used)
            feasibility_cache[key] = result
            return result

        best_options = None
        best_type = "cell"
        best_index = -1
        best_raw_count = 0
        second_domain: int | None = None

        open_cells = [
            cell for cell in range(BOARD_SIZE * BOARD_SIZE)
            if not occupied & (1 << cell)
        ]
        open_cells.sort(
            key=lambda cell: cell_priority(cell, occupied),
            reverse=True,
        )
        for cell in open_cells:
            raw_options = []
            for placement in PLACEMENTS_BY_CELL[cell]:
                if used_pieces & (1 << placement[0]):
                    continue
                if placement[1] & occupied:
                    continue
                raw_options.append(placement)
            if not raw_options:
                stats["dead_ends"] += 1
                failed_states.add(state)
                return False
            options = []
            for placement in raw_options:
                if child_feasible(placement):
                    options.append(placement)
                else:
                    stats["candidates_rejected"] += 1
            if not options:
                stats["dead_ends"] += 1
                failed_states.add(state)
                return False
            option_count = len(options)
            if best_options is None or option_count < len(best_options):
                if best_options is not None and (
                    second_domain is None or len(best_options) < second_domain
                ):
                    second_domain = len(best_options)
                best_options = options
                best_type = "cell"
                best_index = cell
                best_raw_count = len(raw_options)
            elif second_domain is None or option_count < second_domain:
                second_domain = option_count
            if len(best_options) == 1:
                if zero_constraint(occupied, used_pieces):
                    stats["dead_ends"] += 1
                    failed_states.add(state)
                    return False
                break

        if best_options is None or len(best_options) > 1:
            for piece_index, piece_placements in enumerate(PLACEMENTS_BY_PIECE):
                if used_pieces & (1 << piece_index):
                    continue
                raw_options = [
                    placement for placement in piece_placements
                    if not placement[1] & occupied
                ]
                if not raw_options:
                    stats["dead_ends"] += 1
                    failed_states.add(state)
                    return False
                options = []
                for placement in raw_options:
                    if child_feasible(placement):
                        options.append(placement)
                    else:
                        stats["candidates_rejected"] += 1
                if not options:
                    stats["dead_ends"] += 1
                    failed_states.add(state)
                    return False
                option_count = len(options)
                if best_options is None or option_count < len(best_options):
                    if best_options is not None and (
                        second_domain is None or len(best_options) < second_domain
                    ):
                        second_domain = len(best_options)
                    best_options = options
                    best_type = "piece"
                    best_index = piece_index
                    best_raw_count = len(raw_options)
                elif second_domain is None or option_count < second_domain:
                    second_domain = option_count
                if len(best_options) == 1:
                    if zero_constraint(occupied, used_pieces):
                        stats["dead_ends"] += 1
                        failed_states.add(state)
                        return False
                    break

        if best_options is None:
            stats["dead_ends"] += 1
            failed_states.add(state)
            return False

        (
            ordered_options,
            lookahead_dead,
            lookahead_annotations,
        ) = order_candidates(best_options, occupied, used_pieces)
        if not ordered_options:
            stats["dead_ends"] += 1
            failed_states.add(state)
            return False
        environment = (
            cell_environment(best_index, occupied)
            if best_type == "cell"
            else None
        )
        free_cells = (FULL_BOARD_MASK ^ occupied).bit_count()
        component_areas = free_component_areas(occupied)
        candidate_count = len(ordered_options)

        found_solution = False
        for chosen_index, placement in enumerate(ordered_options):
            piece_index, shape_mask, row, column, height, width = placement
            stats["placement_attempts"] += 1
            lookahead_status, lookahead_chain = lookahead_annotations.get(
                placement, ("", 0)
            )
            current_placements.append(
                (piece_index, row, column, height, width)
            )
            current_decisions.append(
                {
                    "piece_index": piece_index,
                    "row": row,
                    "column": column,
                    "height": height,
                    "width": width,
                    "constraint_type": best_type,
                    "pivot_cell": best_index if best_type == "cell" else None,
                    "pivot_piece": best_index if best_type == "piece" else None,
                    "candidates": candidate_count,
                    "raw_candidates": best_raw_count,
                    "chosen_index": chosen_index,
                    "attempts_at_push": stats["placement_attempts"],
                    "cell_environment": environment,
                    "second_domain": second_domain,
                    "free_cells": free_cells,
                    "component_areas": component_areas,
                    "lookahead_dead": lookahead_dead,
                    "lookahead_status": lookahead_status,
                    "lookahead_chain": lookahead_chain,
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
    stats["component_assignment_checks"] = (
        COMPONENT_ASSIGNMENT_CHECKS - assignment_checks_before
    )
    return (
        grids,
        solution_placements,
        decision_traces,
        solution_attempt_totals,
        stats,
    )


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


def build_placement_order(trace: list[dict]) -> list[dict]:
    """Annotate decision trace entries for reporting in placement order."""
    entries = []
    for order, decision in enumerate(trace, start=1):
        piece_name = PIECES[decision["piece_index"]][0]
        entry = {
            "order": order,
            "piece": piece_name,
            "label": PIECE_LABELS[piece_name],
            "row": decision["row"] + 1,
            "column": decision["column"] + 1,
            "height": decision["height"],
            "width": decision["width"],
            "constraint_type": decision["constraint_type"],
            "candidates": decision["candidates"],
            "raw_candidates": decision["raw_candidates"],
            "chosen_index": decision["chosen_index"],
            "attempts_at_push": decision["attempts_at_push"],
            "cell_environment": decision["cell_environment"],
            "second_domain": decision.get("second_domain"),
            "free_cells": decision.get("free_cells"),
            "component_areas": decision.get("component_areas"),
            "lookahead_dead": decision.get("lookahead_dead", 0),
            "lookahead_status": decision.get("lookahead_status", ""),
            "lookahead_chain": decision.get("lookahead_chain", 0),
        }
        if decision["constraint_type"] == "cell":
            entry["pivot_cell_row"] = decision["pivot_cell"] // BOARD_SIZE + 1
            entry["pivot_cell_column"] = decision["pivot_cell"] % BOARD_SIZE + 1
        else:
            entry["pivot_piece"] = PIECE_LABELS[
                PIECES[decision["pivot_piece"]][0]
            ]
        entries.append(entry)
    return entries


def describe_cell_environment(
    environment: dict[str, int] | None,
    language: str,
) -> str:
    """Compact blocker summary of a pivot cell for reports."""
    if not environment:
        return ""
    obstacle = environment.get("obstacle_neighbors", 0)
    blocked = environment.get("blocked_neighbors", 0)
    edge = environment.get("board_edge_sides", 0)
    placed = blocked - obstacle
    if language == "zh":
        parts = []
        if obstacle:
            parts.append(f"{obstacle} 障碍")
        if placed > 0:
            parts.append(f"{placed} 已占")
        if edge:
            parts.append(f"{edge} 贴边")
        return "、".join(parts)
    parts = []
    if obstacle:
        parts.append(f"{obstacle} obstacle")
    if placed > 0:
        parts.append(f"{placed} placed")
    if edge:
        parts.append(f"{edge} edge")
    return ", ".join(parts)


def describe_situation(entry: dict, previous: dict | None, language: str) -> str:
    """Board-level context worth mentioning once for this step, if any."""
    free_cells = entry.get("free_cells")
    areas = entry.get("component_areas") or []
    previous_areas = (previous or {}).get("component_areas") or []
    previous_free = (previous or {}).get("free_cells")
    if len(areas) > 1 and len(areas) != len(previous_areas):
        area_text = "+".join(str(area) for area in areas)
        if language == "zh":
            return f"局面剩 {free_cells} 格、分 {len(areas)} 区（{area_text}）且不可跨区；"
        return (
            f"board splits into {len(areas)} regions "
            f"({area_text}) that pieces cannot cross; "
        )
    if (
        free_cells is not None
        and free_cells <= 16
        and (previous_free is None or previous_free > 16)
    ):
        if language == "zh":
            return f"局面仅剩 {free_cells} 格；"
        return f"only {free_cells} cells left; "
    return ""


def breakthrough_lines(entries: list[dict], language: str) -> list[str]:
    """Walk through the placed pieces once, in placement order."""
    lines = []
    for position, entry in enumerate(entries):
        label = entry["label"]
        size = (
            f"{entry['height']}×{entry['width']}"
            if language == "zh"
            else f"{entry['height']}x{entry['width']}"
        )
        row, column = entry["row"], entry["column"]
        candidates = entry["candidates"]
        excluded = entry["raw_candidates"] - candidates
        alternative = entry["chosen_index"] + 1
        attempts = entry["attempts_at_push"]
        paths_word = "path" if attempts == 1 else "paths"
        second = entry.get("second_domain")
        lookahead_dead = entry.get("lookahead_dead", 0)
        solved_ahead = entry.get("lookahead_status") == "solved"
        is_cell = entry["constraint_type"] == "cell"
        situation = describe_situation(
            entry, entries[position - 1] if position else None, language
        )
        if is_cell:
            pivot_row = entry["pivot_cell_row"]
            pivot_column = entry["pivot_cell_column"]
            env = describe_cell_environment(entry.get("cell_environment"), language)
            env_text = f"（{env}）" if env and language == "zh" else f" ({env})" if env else ""
        if language == "zh":
            if is_cell and candidates == 1:
                extra = f"（原始 {entry['raw_candidates']} 判否 {excluded}）" if excluded else ""
                lines.append(
                    f"第 {entry['order']} 步 · {label} {size}：{situation}"
                    f"锚点格({pivot_row},{pivot_column}){env_text}唯一存活{extra}，"
                    f"强制落({row},{column})；累计 {attempts} 条路径。"
                )
                continue
            if is_cell:
                second_text = (
                    f"，次紧 {second}" if second is not None and second > candidates else ""
                )
                rejected_text = f"；原始 {entry['raw_candidates']} 判否 {excluded}" if excluded else ""
                dead_text = f"，前瞻跳死 {lookahead_dead} 个" if lookahead_dead else ""
                solved_text = "，前瞻确认直达解" if solved_ahead else ""
                lines.append(
                    f"第 {entry['order']} 步 · {label} {size}：{situation}"
                    f"锚点格({pivot_row},{pivot_column}){env_text}存活 {candidates} 种"
                    f"（全场最少{second_text}{rejected_text}）；"
                    f"落({row},{column}) 第 {alternative}/{candidates} 种"
                    f"{dead_text}{solved_text}；累计 {attempts} 条路径。"
                )
                continue
            extra = f"；原始 {entry['raw_candidates']} 判否 {excluded}" if excluded else ""
            if candidates == 1:
                lines.append(
                    f"第 {entry['order']} 步 · {label} {size}：{situation}"
                    f"积木视角全盘唯一可放处{extra}，落({row},{column})；"
                    f"累计 {attempts} 条路径。"
                )
                continue
            second_text = (
                f"，次紧 {second}" if second is not None and second > candidates else ""
            )
            dead_text = f"，前瞻跳死 {lookahead_dead} 个" if lookahead_dead else ""
            solved_text = "，前瞻确认直达解" if solved_ahead else ""
            lines.append(
                f"第 {entry['order']} 步 · {label} {size}：{situation}"
                f"积木视角可放 {candidates} 处（全场最少{second_text}{extra}）；"
                f"落({row},{column}) 第 {alternative}/{candidates} 处"
                f"{dead_text}{solved_text}；累计 {attempts} 条路径。"
            )
            continue
        if is_cell and candidates == 1:
            extra = f" (raw {entry['raw_candidates']}, {excluded} rejected)" if excluded else ""
            lines.append(
                f"Step {entry['order']} · {label} {size}: {situation}"
                f"anchor ({pivot_row},{pivot_column}){env_text}: sole "
                f"surviving cover{extra}, forced ({row},{column}); "
                f"{attempts} {paths_word}."
            )
            continue
        if is_cell:
            detail_parts = []
            if second is not None and second > candidates:
                detail_parts.append(f"next {second}")
            if excluded:
                detail_parts.append(f"raw {entry['raw_candidates']}, {excluded} rejected")
            detail = f" ({'; '.join(detail_parts)})" if detail_parts else ""
            dead_text = f", lookahead skips {lookahead_dead}" if lookahead_dead else ""
            solved_text = ", lookahead completes it" if solved_ahead else ""
            lines.append(
                f"Step {entry['order']} · {label} {size}: {situation}"
                f"anchor ({pivot_row},{pivot_column}){env_text} has "
                f"{candidates} surviving covers, fewest on the board{detail}; "
                f"place ({row},{column}) #{alternative}/{candidates}"
                f"{dead_text}{solved_text}; {attempts} {paths_word}."
            )
            continue
        extra = f" (raw {entry['raw_candidates']}, {excluded} rejected)" if excluded else ""
        if candidates == 1:
            lines.append(
                f"Step {entry['order']} · {label} {size}: {situation}"
                f"piece view: sole spot on the board{extra}, "
                f"placed ({row},{column}); {attempts} {paths_word}."
            )
            continue
        detail_parts = []
        if second is not None and second > candidates:
            detail_parts.append(f"next {second}")
        if excluded:
            detail_parts.append(f"raw {entry['raw_candidates']}, {excluded} rejected")
        detail = f" ({'; '.join(detail_parts)})" if detail_parts else ""
        dead_text = f", lookahead skips {lookahead_dead}" if lookahead_dead else ""
        solved_text = ", lookahead completes it" if solved_ahead else ""
        lines.append(
            f"Step {entry['order']} · {label} {size}: {situation}"
            f"piece view: {candidates} spots left, fewest on the board{detail}; "
            f"place ({row},{column}) #{alternative}/{candidates}"
            f"{dead_text}{solved_text}; {attempts} {paths_word}."
        )
    return lines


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


def overall_summary(document: dict, language: str) -> dict:
    """Derive data-backed strategy notes from the solved decision traces."""
    puzzles = document["puzzles"]
    solved_puzzles = [puzzle for puzzle in puzzles if puzzle["status"] == "solved"]
    solved = len(solved_puzzles)
    unsolved = document["puzzle_count"] - solved

    decisions = [
        entry
        for puzzle in solved_puzzles
        for entry in puzzle["solutions"][0]["placement_order"]
    ]
    total_decisions = len(decisions)
    forced = sum(1 for entry in decisions if entry["candidates"] == 1)
    cell_decisions = [
        entry for entry in decisions if entry["constraint_type"] == "cell"
    ]
    piece_pivots = Counter(
        entry["label"]
        for entry in decisions
        if entry["constraint_type"] == "piece"
    )
    blocked_histogram = Counter(
        entry["cell_environment"]["blocked_neighbors"]
        for entry in cell_decisions
        if entry.get("cell_environment")
    )
    obstacle_adjacent = sum(
        1
        for entry in cell_decisions
        if (entry.get("cell_environment") or {}).get("obstacle_neighbors")
    )
    edge_adjacent = sum(
        1
        for entry in cell_decisions
        if (entry.get("cell_environment") or {}).get("board_edge_sides")
    )
    total_attempts = sum(
        puzzle["search_stats"]["placement_attempts"] for puzzle in puzzles
    )
    total_rejected = sum(
        puzzle["search_stats"].get("candidates_rejected", 0) for puzzle in puzzles
    )
    total_lookahead_prunes = sum(
        puzzle["search_stats"].get("lookahead_prunes", 0) for puzzle in puzzles
    )
    total_lookahead_solved = sum(
        puzzle["search_stats"].get("lookahead_solved", 0) for puzzle in puzzles
    )
    average_attempts = total_attempts / solved if solved else 0.0

    piece_shapes = {
        PIECE_LABELS[name]: (height, width)
        for name, height, width in PIECES
    }
    priority_pieces = [
        f"{label}（{piece_shapes[label][0]}×{piece_shapes[label][1]}）"
        for label, _ in piece_pivots.most_common(3)
    ]

    cell_share = (
        len(cell_decisions) / total_decisions * 100 if total_decisions else 0.0
    )
    piece_share = 100 - cell_share if total_decisions else 0.0
    forced_share = forced / total_decisions * 100 if total_decisions else 0.0
    crowded_share = (
        sum(count for blocked, count in blocked_histogram.items() if blocked >= 2)
        / len(cell_decisions) * 100
        if cell_decisions
        else 0.0
    )
    obstacle_share = (
        obstacle_adjacent / len(cell_decisions) * 100 if cell_decisions else 0.0
    )
    edge_share = (
        edge_adjacent / len(cell_decisions) * 100 if cell_decisions else 0.0
    )

    if language == "zh":
        if priority_pieces:
            piece_breakthrough = (
                f"约束类型：{cell_share:.0f}% 的放置决策由空格级约束触发——"
                "优先找“只剩少数几种覆盖”的格子，而不是按固定顺序放积木；"
                f"积木级约束只占 {piece_share:.0f}%，最常见的是 "
                + "、".join(priority_pieces)
                + "（大块积木在棋盘还空时就可能只剩少量可放位置，需动态检查）。"
            )
        else:
            piece_breakthrough = (
                "约束类型：每一步同时比较空格与积木的存活候选数，"
                "选最紧的约束先处理，不要使用固定积木顺序。"
            )
        crowded_breakthrough = (
            f"受限格子：{crowded_share:.0f}% 的锚点格至少邻接 2 个被占方向"
            f"（障碍格、已放积木或棋盘边界），{obstacle_share:.0f}% 直接邻接"
            f"障碍格，{edge_share:.0f}% 贴着棋盘边。内角与窄缝是最可靠的"
            "突破点，应优先扫描这类格子。"
        )
        forced_breakthrough = (
            f"强制传播与预筛：{forced_share:.0f}% 的放置是节点上的唯一存活候选，"
            "必须立即落子；每个候选摆法在计入搜索路径前，先做“连通区域面积子集和 + "
            "积木形状可容纳 + 互斥子集分配 DP + 黑白格奇偶差”四重判定，注定失败的"
            f"候选直接剪掉（本批共提前否决 {total_rejected} 个候选，不计入搜索路径）。"
        )
        ordering_breakthrough = (
            "分支与排序：每一步选存活候选数最少的空格或积木（MRV）；每个候选摆法"
            "再做深度前瞻——先沿唯一候选链强制推进，再在开放前沿试探一层分支，"
            f"证实死路的候选直接跳过（本批 {total_lookahead_prunes} 个），"
            f"前瞻中已排完全部的候选优先（本批 {total_lookahead_solved} 个）；"
            "其余候选按强制链长度、子节点最少存活数（LCV）、接触度依次排序。"
        )
        status = (
            f"共 {document['puzzle_count']} 道题，已解出 {solved} 道；"
            f"平均每道题 {average_attempts:.1f} 条搜索路径"
            f"（共 {total_attempts} 条；8 个积木各放一次的理论下限是 8 条）。"
            f"{unsolved} 道题未找到解法。"
        )
        return {
            "title": "整体求解思路",
            "key_breakthroughs": [
                piece_breakthrough,
                crowded_breakthrough,
                forced_breakthrough,
                ordering_breakthrough,
            ],
            "status": status,
        }

    if priority_pieces:
        piece_breakthrough = (
            f"Constraint type: {cell_share:.0f}% of placement decisions are "
            "triggered by cell-level constraints — look for cells that only "
            "few covers can fill instead of placing pieces in a fixed order; "
            f"piece-level constraints account for only {piece_share:.0f}%, "
            "most often "
            + ", ".join(priority_pieces)
            + " (large pieces may have only a few legal spots while the board "
            "is still open, so check them dynamically)."
        )
    else:
        piece_breakthrough = (
            "Constraint type: compare surviving candidate counts of both cells "
            "and pieces at every step, handle the tightest constraint first, "
            "and never use a fixed piece order."
        )
    crowded_breakthrough = (
        f"Constrained cells: {crowded_share:.0f}% of pivot cells have at least "
        f"2 blocked sides (obstacles, placed pieces, or the board edge), "
        f"{obstacle_share:.0f}% touch an obstacle directly, and {edge_share:.0f}% "
        "sit on the board edge. Inside corners and narrow gaps are the most "
        "reliable breakthroughs and should be scanned first."
    )
    forced_breakthrough = (
        f"Forced propagation and pre-screening: {forced_share:.0f}% of "
        "placements are unique surviving candidates and can be committed "
        "immediately; before any candidate becomes a search path it must pass "
        "connected-region area subset sums, piece shape fit, disjoint "
        "subset assignment, and a black/white parity check — doomed "
        f"candidates are rejected outright ({total_rejected} rejected in this "
        "batch, none counted as search paths)."
    )
    ordering_breakthrough = (
        "Branching and ordering: branch on the open cell or unused piece with "
        "the fewest surviving candidates (MRV); every candidate then gets a "
        "deep lookahead — follow its forced placements, then probe one bounded "
        f"branching level at the open frontier ({total_lookahead_prunes} "
        "lookahead-dead candidates skipped in this batch, "
        f"{total_lookahead_solved} solved-ahead candidates tried first); the "
        "rest are ordered by forced-chain length, then by the exact minimum "
        "surviving domain of the child (LCV), then by contact score."
    )
    status = (
        f"{solved} of {document['puzzle_count']} puzzles solved; "
        f"{average_attempts:.1f} search paths per puzzle on average "
        f"({total_attempts} in total; the theoretical floor is 8, one per "
        f"piece). {unsolved} puzzle(s) had no solution found."
    )
    return {
        "title": "Overall Solving Strategy",
        "key_breakthroughs": [
            piece_breakthrough,
            crowded_breakthrough,
            forced_breakthrough,
            ordering_breakthrough,
        ],
        "status": status,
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
        search_stats = puzzle.get("search_stats") or {}
        attempts = search_stats.get("placement_attempts", 0)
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
            attempts_note = f"搜索路径 {attempts} 条"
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
            attempts_note = f"{attempts} search path(s)"

        boards = []
        solutions = puzzle["solutions"]
        if solutions:
            for solution_index, solution in enumerate(solutions, start=1):
                if len(solutions) > 1:
                    board_title = (
                        f"解法 {solution_index} · {attempts_note}"
                        if is_chinese
                        else f"Solution {solution_index} · {attempts_note}"
                    )
                else:
                    board_title = f"{solution_heading} · {attempts_note}"
                summary_points = solution.get(
                    "core_summary_zh" if is_chinese else "core_summary",
                    [],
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
    overall_section = (
        '<section class="overall-summary">'
        f'<h2>{escape(overall["title"])}</h2>'
        f'<p class="overall-status">{escape(overall["status"])}</p>'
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
        ".solution h3{margin:0 0 6px;font-size:15px}"
        ".solution{max-width:760px}"
        ".core-summary{max-width:760px;margin-top:8px;padding:8px 10px;"
        "background:#f5f7fa;border-left:3px solid #6d7785;font-size:12.5px}"
        ".core-summary ul{margin:4px 0 0;padding-left:18px}"
        ".core-summary li{margin:2px 0}"
        ".overall-summary{background:white;border-radius:10px;padding:16px;"
        "margin-bottom:18px;box-shadow:0 2px 8px rgba(0,0,0,.08)}"
        ".overall-summary h2,.overall-summary h3{margin-top:0}"
        ".overall-status{font-weight:700;color:#4e5966}"
        ".status{border-radius:999px;padding:5px 9px;font-size:13px;"
        "background:#dfe5ec}.status.solved{background:#d7ead8}"
        ".status.unsolved,.status.area_mismatch,.status.invalid{background:#f1d3d3}"
        ".numbered-board{display:grid;grid-template-columns:22px repeat(8,44px) 22px;"
        "grid-template-rows:22px repeat(8,44px) 22px;"
        "border:3px solid #202020;border-radius:3px;background:#f4f4f4;"
        "overflow:hidden;width:max-content}"
        ".cell{box-sizing:border-box;border:0;display:flex;align-items:center;"
        "justify-content:center;font-weight:700;font-size:15px;color:#222}"
        ".cell.piece-top{border-top:2px solid #202020}"
        ".cell.piece-bottom{border-bottom:2px solid #202020}"
        ".cell.piece-left{border-left:2px solid #202020}"
        ".cell.piece-right{border-right:2px solid #202020}"
        ".cell.obstacle{border:0}"
        ".axis{display:flex;align-items:center;justify-content:center;"
        "font-size:11px;font-weight:700;color:#333;background:#f4f4f4}"
        "@media(min-width:1180px){.puzzle-grid{grid-template-columns:"
        "repeat(2,minmax(520px,1fr))}}"
        "@media(max-width:700px){.page{padding:12px}"
        ".numbered-board{grid-template-columns:18px repeat(8,36px) 18px;"
        "grid-template-rows:18px repeat(8,36px) 18px}"
        ".cell{font-size:13px}.axis{font-size:10px}}"
        "@page{size:A4 portrait;margin:8mm}"
        "@media print{"
        "*,*::before,*::after{-webkit-print-color-adjust:exact!important;"
        "print-color-adjust:exact!important;color-adjust:exact!important}"
        "html,body{background:#fff!important}"
        ".page{max-width:none;padding:0}"
        ".puzzle-grid{display:grid;grid-template-columns:repeat(2,1fr);"
        "gap:2px 5px}"
        ".solutions{display:block}"
        ".puzzle-card{box-sizing:border-box;padding:4px;margin:0;"
        "break-inside:avoid;break-inside:avoid-page;page-break-inside:avoid;"
        "box-shadow:none;border:1px solid #bbb;min-height:138mm}"
        ".solution,.numbered-board{max-width:none;break-inside:avoid;"
        "page-break-inside:avoid}"
        ".puzzle-card header{margin-bottom:1px;gap:4px}"
        ".puzzle-card h2{font-size:11px}"
        ".status{font-size:7px;padding:1px 4px}"
        ".solution h3{font-size:10px;margin:0 0 1px}"
        ".core-summary{max-width:none;margin-top:1px;padding:2px 4px;"
        "font-size:9.2px;line-height:1.27}"
        ".core-summary strong{font-size:9.6px}"
        ".core-summary ul{margin:1px 0 0;padding-left:10px}"
        ".core-summary li{margin:0}"
        ".numbered-board{grid-template-columns:14px repeat(8,28px) 14px;"
        "grid-template-rows:14px repeat(8,28px) 14px;border-width:2px}"
        ".cell{font-size:9.5px}.axis{font-size:7px}"
        ".overall-summary{break-inside:avoid;page-break-inside:avoid;"
        "box-shadow:none;border:1px solid #bbb;padding:6px 8px;"
        "font-size:8.5px}"
        ".overall-summary h2{font-size:12px;margin:0 0 2px}"
        ".overall-summary h3{font-size:9px;margin:2px 0}"
        ".overall-summary ul{margin:2px 0 0;padding-left:12px}"
        ".overall-summary li{margin:1px 0}"
        ".overall-status{margin:2px 0;font-size:9px}"
        "h1{font-size:16px;margin:0 0 2px}"
        ".subtitle{font-size:9px;margin:0 0 4px}"
        ".legend{font-size:8px;gap:8px;padding:3px 5px;margin-bottom:4px}"
        ".swatch{width:9px;height:9px}"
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
    global COMPONENT_ASSIGNMENT_CHECKS
    COMPONENT_ASSIGNMENT_CHECKS = 0
    components_match_remaining_pieces.cache_clear()
    results = []
    total_stats = {
        "visited_states": 0,
        "placement_attempts": 0,
        "candidates_rejected": 0,
        "component_area_prunes": 0,
        "component_piece_prunes": 0,
        "zero_prunes": 0,
        "dead_ends": 0,
        "memo_hits": 0,
        "component_assignment_checks": 0,
        "lookahead_prunes": 0,
        "lookahead_solved": 0,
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
                    "search_stats": {},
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
                    "search_stats": {},
                }
            )
            continue

        (
            grids,
            puzzle_placements,
            traces,
            attempt_totals,
            search_stats,
        ) = solve_puzzle(obstacles, limit)
        for key in total_stats:
            total_stats[key] += search_stats[key]
        solutions = []
        for grid, solution_placements, trace, attempt_total in zip(
            grids, puzzle_placements, traces, attempt_totals
        ):
            placement_order = build_placement_order(trace)
            solutions.append(
                {
                    "grid": format_grid(grid),
                    "placements": label_placements(solution_placements),
                    "attempts_total": attempt_total,
                    "placement_order": placement_order,
                    "core_summary": breakthrough_lines(placement_order, "en"),
                    "core_summary_zh": breakthrough_lines(placement_order, "zh"),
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
    document = {
        "board_size": 8,
        "pieces": [
            {"piece": name, "height": height, "width": width}
            for name, height, width in PIECES
        ],
        "puzzle_count": len(puzzles),
        "search_stats": total_stats,
        "puzzles": results,
    }
    document["overall_summary"] = {
        language: overall_summary(document, language)
        for language in ("zh", "en")
    }
    return document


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
    total_attempts = document["search_stats"]["placement_attempts"]
    average_attempts = total_attempts / len(document["puzzles"]) if document["puzzles"] else 0.0
    print(
        f"Solved {solved}/{document['puzzle_count']} puzzles; "
        f"{total_attempts} search paths in total "
        f"({average_attempts:.1f} per puzzle). "
        f"JSON written to {output_path}; HTML written to {html_output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
