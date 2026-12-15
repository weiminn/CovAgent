#!/usr/bin/env python3
"""Ablate the feedback/refinement portion of the dynamic edge instrumentation
module by truncating binary-instrumentation logs to their first validation loop.

For each package under
    ``logs/<model_slug>/binary_instrumentations/<src_ablation>/<pkg>/``
this script produces a mirrored tree under
    ``logs/<model_slug>/binary_instrumentations/<dst_ablation>/<pkg>/``
where:

  * Activity summary logs (``{ts}_{activity}.log`` — the canonical log without
    a trailing ``_{iter_ts}`` suffix) are truncated so that only the **first**
    ``[Validation LLM ENTRY] Extracted Frida Instrumentation Script:`` segment
    survives.  No synthetic ``[Script Validated Successfully!]`` marker is
    emitted: ``utils_instrumentations.load_instrumentations`` therefore only
    loads scripts for activities that were successfully launched within a single
    attempt (single-loop successes are copied verbatim and retain their original
    marker).  Activities that required refinement are skipped by the loader,
    matching the ablation goal of removing the feedback/refinement component.

  * General logs (``{ts}_general.log``) are truncated at the first
    ``[LOOP N]`` line with ``N > 1`` and a synthetic
    ``['Done ', '<activity>']`` line is appended so that
    ``compute_analysis_costs.py`` still counts the activity as completed.

  * Everything else (per-iteration ``_{iter_ts}.log`` logcat dumps, PNG
    screenshots, etc.) is copied verbatim; none of those files are read by
    ``utils_instrumentations.py``.

The destination directory must not already exist, to prevent clobbering an
existing ablation folder.

Usage:
    ./venv/bin/python ablate_refinement.py <src_ablation_dir> <dst_ablation_name>

Examples:
    ./venv/bin/python ablate_refinement.py \\
        logs/openrouter-deepseek-deepseek-v4-pro/binary_instrumentations/full \\
        no_refinement
"""

import argparse
import os
import re
import shutil
import sys

import env_vars

# Mirror of the delimiter-anchored regex used by utils_instrumentations.py so
# that our hand-truncated logs split into the exact same segments the loader
# expects.
_DELIM_LINE = re.compile(
    rf'^[ \t]*{re.escape(env_vars.delimiter)}[ \t]*$', re.MULTILINE
)
_DELIM = env_vars.delimiter

# Matches the summary-log validation-entry segment header.
_VAL_ENTRY_PREFIX = '[Validation LLM ENTRY] Extracted Frida Instrumentation Script:'

# Matches ``[LOOP N]`` in general logs; used to find the first refinement loop.
_LOOP_RE = re.compile(r'\[LOOP\s+(\d+)\]')
# Matches the ``Analyzing Activity`` / ``Done`` bracket lines.
_BRACKET_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\s*\|\s*"
    r"\['(?P<kind>Analyzing Activity|Done )',\s*'(?P<act>[^']*)'\]"
)


def _truncate_activity_log(file_str: str) -> str:
    """Truncate an activity summary log to its first validation entry.

    Returns the (possibly truncated) file contents.  If the log already
    represents a single successful validation with no refinement, it is
    returned unchanged.
    """
    if _VAL_ENTRY_PREFIX not in file_str:
        # Agent never produced a script; nothing to truncate.  The loader will
        # skip this file because there is no [Script Validated Successfully!].
        return file_str

    segments = _DELIM_LINE.split(file_str.strip())

    first_val_idx = None
    val_count = 0
    for i, seg in enumerate(segments):
        first_line = seg.strip().split('\n', 1)[0]
        if first_line.startswith(_VAL_ENTRY_PREFIX):
            val_count += 1
            if first_val_idx is None:
                first_val_idx = i

    has_success = '[Script Validated Successfully!]' in file_str

    # A single-loop success: the Loop-1 script was validated on the first
    # attempt, so the original already carries the success marker.  Copy it
    # verbatim so ``utils_instrumentations.load_instrumentations`` keeps
    # loading the (only) script.
    if val_count == 1 and has_success:
        return file_str

    # No validation entry segment but the marker somehow exists — keep verbatim.
    if first_val_idx is None:
        return file_str

    # Every other case (Loop-1 failed and the agent refined it in later loops,
    # or all loops failed) means the Loop-1 script was NOT successfully
    # launched within a single attempt.  We keep the Loop-1 validation-entry
    # segment for the record but deliberately do NOT emit a success marker, so
    # ``utils_instrumentations.load_instrumentations`` skips this activity —
    # matching the ablation goal of only loading scripts that succeeded in one
    # attempt.
    kept = segments[: first_val_idx + 1]
    truncated = f'\n{_DELIM}\n'.join(kept)
    truncated = truncated.rstrip('\n') + '\n'
    return truncated


def _truncate_general_log(file_str: str) -> str:
    """Truncate a general log at the first ``[LOOP N>1]`` line.

    A synthetic ``['Done ', '<activity>']`` line is appended (using the
    timestamp of the removed ``[LOOP N]`` line) so that
    ``compute_analysis_costs.py`` still registers the activity as completed.
    """
    lines = file_str.split('\n')

    loop_gt1_idx = None
    loop_gt1_ts = None
    for i, line in enumerate(lines):
        m = _LOOP_RE.search(line)
        if m and int(m.group(1)) > 1:
            loop_gt1_idx = i
            ts_m = re.match(r'^(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\s*\|', line)
            loop_gt1_ts = ts_m.group(1) if ts_m else None
            break

    if loop_gt1_idx is None:
        # No refinement loop; nothing to truncate.
        return file_str

    # Find the most recent ``Analyzing Activity`` before the loop-N line.
    activity = None
    for line in lines[:loop_gt1_idx]:
        m = _BRACKET_RE.match(line)
        if m and m.group('kind') == 'Analyzing Activity':
            activity = m.group('act')

    kept = lines[:loop_gt1_idx]
    if activity and loop_gt1_ts:
        kept.append(f"{loop_gt1_ts} | ['Done ', '{activity}']")
    return '\n'.join(kept)


def _is_iter_log(fname: str) -> bool:
    """True if fname looks like a per-iteration refinement log.

    These carry a trailing ``_{iter_ts}`` before ``.log`` and are explicitly
    skipped by ``utils_instrumentations.load_instrumentations`` via its
    ``_ITER_SUFFIX`` regex.
    """
    return fname.endswith('.log') and re.search(r'_\d+\.\d+\.log$', fname) is not None


def _is_summary_log(fname: str) -> bool:
    """True for the canonical activity summary log (no iter suffix, not general)."""
    if not fname.endswith('.log'):
        return False
    stem = fname[:-len('.log')]
    if stem.endswith('_general'):
        return False
    return not re.search(r'_\d+\.\d+$', stem)


def _process_package(src_pkg_dir: str, dst_pkg_dir: str) -> None:
    os.makedirs(dst_pkg_dir, exist_ok=False)
    for fname in os.listdir(src_pkg_dir):
        src_path = os.path.join(src_pkg_dir, fname)
        dst_path = os.path.join(dst_pkg_dir, fname)

        if not os.path.isfile(src_path):
            # Should not happen in these dirs, but be safe.
            shutil.copy2(src_path, dst_path)
            continue

        if fname.endswith('_general.log'):
            with open(src_path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
            with open(dst_path, 'w', encoding='utf-8') as f:
                f.write(_truncate_general_log(content))
        elif _is_summary_log(fname):
            with open(src_path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
            with open(dst_path, 'w', encoding='utf-8') as f:
                f.write(_truncate_activity_log(content))
        else:
            # Per-iteration logcat dumps, PNGs, etc. — copy verbatim.  These
            # are not consulted by utils_instrumentations.load_instrumentations.
            shutil.copy2(src_path, dst_path)


def ablate(src_dir: str, dst_name: str) -> str:
    """Truncate every package under ``src_dir`` into a sibling ``dst_name`` dir.

    Returns the absolute path of the created ablation directory.
    """
    src_dir = os.path.abspath(src_dir)
    if not os.path.isdir(src_dir):
        raise FileNotFoundError(f"Source ablation directory not found: {src_dir}")

    parent = os.path.dirname(src_dir.rstrip(os.sep))
    dst_dir = os.path.join(parent, dst_name)
    if os.path.exists(dst_dir):
        raise FileExistsError(
            f"Destination already exists (refusing to overwrite): {dst_dir}"
        )

    os.makedirs(dst_dir, exist_ok=False)
    for entry in sorted(os.listdir(src_dir)):
        src_pkg_dir = os.path.join(src_dir, entry)
        if not os.path.isdir(src_pkg_dir):
            continue
        dst_pkg_dir = os.path.join(dst_dir, entry)
        _process_package(src_pkg_dir, dst_pkg_dir)

    return dst_dir


def _parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Ablate the refinement/feedback loops from binary-instrumentation "
            "logs by truncating each activity to its first validation attempt."
        )
    )
    parser.add_argument(
        'src_dir',
        help=(
            "Source binary-instrumentations ablation directory, e.g. "
            "logs/openrouter-deepseek-deepseek-v4-pro/binary_instrumentations/full"
        ),
    )
    parser.add_argument(
        'dst_name',
        help=(
            "Name of the new ablation folder to create as a sibling of the "
            "source, e.g. 'no_refinement' -> "
            ".../binary_instrumentations/no_refinement"
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    try:
        dst_dir = ablate(args.src_dir, args.dst_name)
    except (FileNotFoundError, FileExistsError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(f"Wrote ablated instrumentations to: {dst_dir}")
    return 0

    # python ablate_refinement.py logs/openrouter-deepseek-deepseek-v4-pro/binary_instrumentations/full ablated_refinement


if __name__ == '__main__':
    raise SystemExit(main())
