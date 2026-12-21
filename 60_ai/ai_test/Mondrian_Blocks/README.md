# Mondrian Blocks

## Mondrian Blocks Image Reader

Detect the 8x8 boards and black obstacle cells on the challenge cards in an image:

```bash
python mondrian_blocks_image_reader.py
python mondrian_blocks_image_reader.py path\to\image.jpg --json
```

The default image is `Mondrian_Blocks\67-85.jpg`. Install the packages in
`requirements.txt` and make Tesseract OCR available (set `TESSERACT_CMD` if
needed). Puzzles are sorted by the number printed on each card; if a number
cannot be read, a warning is printed and the layout is still included with
`card_number: null` after the numbered puzzles. Black-cell coordinates are
1-based `(row, column)`. Normal execution prints progress for the four main
steps and per-board processing, along with any warnings. OCR and obstacle
recognition for multiple cards run concurrently. The reader reuses an in-process
Tesseract API for each card to avoid repeatedly starting the OCR executable.
A size-gap filter discards smaller inner-grid contours when they are detected
alongside card outlines.
Card labels are read using multiple Tesseract page-segmentation modes and
edge-appropriate orientations. If red label detection fails, the reader OCRs
overlapping edge-label crops before falling back to separate digit recognition.
Sampling bounds account for colored card frames that remain after rectification,
including frames that are present on only one side, before sampling the centers
of all 64 grid cells. If the grid is inset in the rectified card, its square
border is detected from image edges to align cell sampling with the actual grid.
Local brightness comparisons and the visibility of the printed tile outlines
reduce shadow and glare errors; continuous obstacle runs recover a weakly
contrasting cell between two stronger cells.
The six strongest cells are reported because these challenge boards contain six
obstacles. JSON results, including the recognized `card_number`, are saved
beside the input image using its filename with a `.json` extension by default.
Use `-o path\to\output.json` to select another output file. Add `--json` to
also print the machine-readable
results to standard output.

## Mondrian Blocks Solver

Solve every puzzle in a detector JSON file with the standard Mondrian Blocks
piece set:

```bash
python mondrian_blocks_solver.py Mondrian_Blocks\68-86.json
python mondrian_blocks_solver.py path\to\puzzles.json --limit 5
python mondrian_blocks_solver.py path\to\puzzles.json --all-solutions
python mondrian_blocks_solver.py path\to\puzzles.json --output path\to\solutions.json
python mondrian_blocks_solver.py path\to\puzzles.json --html-output path\to\solutions.html
```

By default, the solver writes both `<input-name>_solutions.json` and
`<input-name>_solutions.html` beside the input file. Each puzzle has one solution
by default. Use `--limit N` to request up to N solutions per puzzle or
`--all-solutions` to find every solution. Puzzles are solved and written in
ascending `card_number` order; puzzles without a numeric card number appear last.

The solver precomputes each piece placement as a bitmask, indexed by both the
cells it covers and the piece it uses. Exact-cover search applies
minimum-remaining-values (MRV) across both uncovered cells and unused pieces,
branching on whichever has fewer legal placements. After each placement, the
solver checks whether connected empty regions can be assigned disjoint subsets
of remaining pieces, considering whether each piece has a legal placement
inside each region. Cell pivots are ordered by obstacle adjacency, already
occupied neighbors, and board-edge constraints. Impossible states are pruned,
and failed search states are memoized.

The JSON output includes aggregate and per-puzzle search counters:
`visited_states` counts recursive states entered, `placement_attempts` counts
candidate placements explored, `component_area_prunes` counts area-incompatible
regions, `component_piece_prunes` counts regions rejected by piece compatibility
or disjoint subset assignment, `component_assignment_checks` counts cache-miss
subset-DP evaluations, `dead_ends` counts states with no legal candidate, and
`memo_hits` counts failed states skipped from the cache. These counters are not
displayed in the HTML report.

The HTML report uses blue for B1, white for W1/W2/W3, red for R1/R2, yellow
for Y1/Y2, and black for obstacles. The legend names match the labels printed
inside each solution board. Two puzzle cards may appear side by side when the
page is wide enough. Each piece boundary is a 2px line, half the 4px board
frame, and there are no grid lines inside pieces. Row and column numbers surround
each 8x8 board. Each solution lists only its own most constrained or forced
placements as core breakthroughs. The overall key breakthroughs are derived
from puzzle decision traces and highlight constrained large pieces and cells
narrowed by obstacles, placed pieces, or board edges. No generic fastest-search
workflow or search-statistics panel is shown.
The HTML report is split into two consecutive sections: Chinese first, followed
by English.
For printing or saving as PDF, the report uses A4 portrait pages with two
columns, targets four compact puzzle cards per page, and keeps each complete
puzzle card (question, board, and solution summary) together across page breaks.
The overall strategy panel remains visible in print; the first page may therefore
contain fewer puzzles than later pages.
If your browser offers a `Background graphics` or `Print backgrounds` option,
enable it in the print dialog to preserve colored piece fills.
