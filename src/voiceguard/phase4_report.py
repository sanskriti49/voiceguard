"""Compatibility wrapper for the offline evaluation and report generator."""

from .evaluate import (
    atomic_text,
    backlog_growth,
    calibration_svg,
    draw,
    format_value,
    generate,
    main,
    merge_trials,
    read_json,
    short_runs,
    table,
)

__all__ = [
    "atomic_text",
    "backlog_growth",
    "calibration_svg",
    "draw",
    "format_value",
    "generate",
    "main",
    "merge_trials",
    "read_json",
    "short_runs",
    "table",
]

if __name__ == "__main__":
    main()
