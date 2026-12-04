"""Background preflight estimates for Riri Splitter."""
from __future__ import annotations

import fnmatch
import io
import math
import os
import tokenize
from pathlib import Path
from typing import Any

from . import engine

SAMPLE_BYTES = 64 * 1024


def _decode_sample(raw: bytes, encoding: str, path: Path) -> str:
    # Check UTF-32 before UTF-16 because the little-endian UTF-32 BOM starts
    # with the UTF-16LE BOM bytes.
    if raw.startswith(b"\xff\xfe\x00\x00"):
        payload, codec = raw[4:], "utf-32-le"
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        payload, codec = raw[4:], "utf-32-be"
    elif raw.startswith(b"\xef\xbb\xbf"):
        payload, codec = raw[3:], "utf-8"
    elif raw.startswith(b"\xff\xfe"):
        payload, codec = raw[2:], "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        payload, codec = raw[2:], "utf-16-be"
    else:
        payload = raw
        codec = encoding if encoding.lower() != "auto" else "utf-8"
        if encoding.lower() == "auto" and path.suffix.lower() in {".py", ".pyi"}:
            try:
                codec, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            except (SyntaxError, UnicodeDecodeError):
                codec = "utf-8"
    try:
        return payload.decode(codec, errors="replace")
    except (LookupError, UnicodeError):
        return payload.decode("utf-8", errors="replace")

def estimate_source(source: str | Path, output: str | Path, settings: dict[str, Any]) -> dict[str, Any]:
    """Estimate file and part loads; all sampled values are explicitly approximate."""
    # Preserve the path spelling used by os.walk(); Windows resolve() may
    # canonicalize a long path to its 8.3 alias and break relative_to().
    source_path = Path(source).expanduser().absolute()
    input_root = source_path if source_path.is_dir() else source_path.parent
    output_path = Path(output).expanduser().absolute()
    output_resolved = output_path.resolve()
    raw_extensions = str(settings.get("extensions", "")).strip()
    extensions = (
        {("." + item.strip().lstrip(".")).lower() for item in raw_extensions.split(",") if item.strip()}
        if raw_extensions else set(engine.SUPPORTED_EXTENSIONS)
    )
    filter_extensions = settings.get("filter_extensions", True) is True
    include_subfolders = settings.get("include_subfolders", True) is True
    extended_context = settings.get("extended_context", True) is True
    patterns = [item.strip() for item in str(settings.get("ignore_patterns", "")).split(",") if item.strip()]
    max_file_mb = float(settings.get("max_file_mb", 128) or 0)
    if not math.isfinite(max_file_mb) or max_file_mb < 0:
        raise ValueError("Maximum file size must be a finite, non-negative number.")
    max_file_bytes = max_file_mb * 1024 * 1024 if max_file_mb > 0 else 0
    paths, scan_report = engine.scan_source_files(
        source_path,
        output_path,
        recursive=include_subfolders,
        extensions=extensions,
        filter_extensions=filter_extensions,
        ignored_patterns=patterns,
    )

    max_lines = max(1, int(settings["max_lines"]))
    soft_max_lines = max_lines + (
        max_lines * engine.SEMANTIC_LINE_OVERSHOOT_PERCENT // 100
    )
    max_bytes = max(1, int(settings["max_bytes_kb"]) * 1024)
    max_tokens = max(1, int(settings["max_tokens"]))
    threshold_lines = max(0, int(settings["threshold_lines"]))
    threshold_bytes = max(0, int(settings["threshold_bytes_kb"]) * 1024)
    target_parts = max(2, int(settings.get("target_parts", 4)))
    exact_parts = settings.get("strategy") == "exact_parts"
    include_sensitive = settings.get("include_sensitive") is True

    files = 0
    split_candidates = 0
    skipped_sensitive = 0
    skipped_binary = 0
    skipped_large = 0
    skipped_unreadable = 0
    total_bytes = 0
    split_source_bytes = 0
    total_lines = 0
    total_tokens = 0
    total_parts = 0
    total_parts_min = 0
    total_parts_max = 0
    infeasible_files = 0
    file_details: list[dict[str, Any]] = []

    def ceil_parts(value: int, budget: int) -> int:
        return max(1, math.ceil(value / budget))

    def distribute(total: int, count: int) -> list[int]:
        base, remainder = divmod(max(0, total), count)
        return [base + (1 if index < remainder else 0) for index in range(count)]

    for path in paths:
        try:
            size = path.stat().st_size
            if max_file_bytes and size > max_file_bytes:
                skipped_large += 1
                continue
            if not include_sensitive and engine._looks_sensitive(path, input_root):
                skipped_sensitive += 1
                continue
            with path.open("rb") as stream:
                sample = stream.read(SAMPLE_BYTES)
        except OSError:
            skipped_unreadable += 1
            continue
        if engine._is_binary(sample, str(settings.get("encoding", "auto"))):
            skipped_binary += 1
            continue

        sample_text = _decode_sample(sample, str(settings.get("encoding", "auto")), path)
        files += 1
        total_bytes += size
        whole_file_sample = size <= len(sample)
        sampled = not whole_file_sample and bool(sample)
        lines = max(1, len(engine.physical_lines(sample_text))) if sample_text else (1 if size else 0)
        tokens = engine.rough_tokens(sample_text) if sample_text else 0
        available_atoms: int | None = None
        exact_plan_feasible: bool | None = None
        exact_plan_error = ""
        if not sampled:
            try:
                codec, bom, full_text = engine.detect_encoding(
                    sample, path, str(settings.get("encoding", "auto"))
                )
                atoms = engine.make_atoms(full_text, codec, bom, max_bytes, max_tokens)
                available_atoms = len(atoms)
                if exact_parts:
                    if target_parts > available_atoms:
                        exact_plan_feasible = False
                        exact_plan_error = (
                            f"only {available_atoms} non-empty split atom(s) are available"
                        )
                    else:
                        try:
                            engine.make_partition(
                                atoms,
                                engine.analyse_source(full_text, path),
                                max_lines=max_lines,
                                max_bytes=max_bytes,
                                max_tokens=max_tokens,
                                target_parts=target_parts,
                            )
                            exact_plan_feasible = True
                        except RuntimeError as exc:
                            exact_plan_error = str(exc)
                            lowered = exact_plan_error.casefold()
                            if "safe limit" in lowered or "safe work limit" in lowered:
                                exact_plan_feasible = None
                            else:
                                exact_plan_feasible = False
            except (OSError, ValueError, RuntimeError) as exc:
                # Do not claim exact-part feasibility if decoding, atomization,
                # or the bounded planner could not verify the complete file.
                available_atoms = None
                exact_plan_feasible = None
                exact_plan_error = str(exc)
        if sampled:
            multiplier = size / len(sample)
            lines = max(1, round(lines * multiplier))
            tokens = max(1, round(tokens * multiplier))
        total_lines += lines
        total_tokens += tokens

        required = {
            "lines": ceil_parts(lines, max_lines),
            "size": ceil_parts(size, max_bytes),
            "tokens": ceil_parts(tokens, max_tokens),
        }
        minimum_parts = max(required.values())
        drivers = [name for name, count in required.items() if count == minimum_parts]
        relaxed_required = (
            dict(required)
            if exact_parts else {
                "lines": ceil_parts(lines, soft_max_lines),
                "size": required["size"],
                "tokens": required["tokens"],
            }
        )
        tolerant_minimum_parts = max(relaxed_required.values())
        threshold_triggered = (
            lines >= threshold_lines
            or size >= threshold_bytes
            or tokens > max_tokens
        )
        file_item: dict[str, Any] = {
            "source": str(path.relative_to(source_path)) if source_path.is_dir() else path.name,
            "absolute_source": str(path),
            "status": "kept",
            "reason": "",
            "lines": lines,
            "bytes": size,
            "tokens": tokens,
            "sampled": sampled,
            "sample_bytes": len(sample),
            "confidence": "64 KiB prefix sample; line/token totals are scaled estimates" if sampled else "whole file sampled",
            "parts_by_budget": required,
            "parts_by_tolerance": relaxed_required,
            "part_count_drivers": drivers,
            "minimum_budget_parts": minimum_parts,
            "available_atoms": available_atoms,
            "exact_parts_feasibility": (
                "planner_verified" if exact_plan_feasible is True else
                "planner_infeasible" if exact_plan_feasible is False else
                ("sampled_unverified" if sampled else "planner_unverified")
            ),
            "soft_line_limit": soft_max_lines,
            "estimated_parts_min": tolerant_minimum_parts,
            "estimated_parts_max": minimum_parts,
            "estimated_parts_delta": minimum_parts - tolerant_minimum_parts,
            "requested_parts": target_parts if exact_parts else None,
            "parts": [],
        }

        if not threshold_triggered:
            file_item["estimated_parts_min"] = 0
            file_item["estimated_parts_max"] = 0
            file_item["estimated_parts_delta"] = 0
            file_item["reason"] = "Below split thresholds; the source remains whole."
            file_details.append(file_item)
            continue

        if exact_parts:
            if target_parts < minimum_parts:
                split_candidates += 1
                infeasible_files += 1
                parts = minimum_parts
                file_item["estimated_parts_min"] = minimum_parts
                file_item["estimated_parts_max"] = minimum_parts
                file_item["estimated_parts_delta"] = 0
                file_item["status"] = "infeasible"
                driver_text = ", ".join(drivers)
                file_item["reason"] = (
                    f"Requested {target_parts} parts cannot satisfy all configured budgets. "
                    f"At least {minimum_parts} parts are required; limiting driver: {driver_text}."
                )
            elif exact_plan_feasible is False:
                infeasible_files += 1
                parts = 0
                file_item["estimated_parts_min"] = 0
                file_item["estimated_parts_max"] = 0
                file_item["estimated_parts_delta"] = 0
                file_item["status"] = "infeasible"
                file_item["reason"] = (
                    f"Requested {target_parts} parts cannot be produced by the current exact planner: "
                    f"{exact_plan_error or 'no valid contiguous partition satisfies every budget.'}"
                )
            else:
                parts = target_parts
                file_item["estimated_parts_min"] = target_parts
                file_item["estimated_parts_max"] = target_parts
                file_item["estimated_parts_delta"] = 0
                file_item["status"] = "split" if exact_plan_feasible is True else "unverified"
                if exact_plan_feasible is None:
                    file_item["reason"] = (
                        f"Requested {target_parts} parts meets the aggregate budget lower bound "
                        f"({minimum_parts}), but the exact planner could not verify feasibility "
                        f"({exact_plan_error or 'only a prefix sample was available'})."
                    )
                else:
                    file_item["reason"] = (
                        f"Exact planner verified {target_parts} contiguous parts within all configured budgets; "
                        f"the aggregate budget lower bound is {minimum_parts} part(s) and "
                        f"{available_atoms} split atoms are available."
                    )
        else:
            if tolerant_minimum_parts <= 1:
                file_item["estimated_parts_min"] = 0
                file_item["estimated_parts_max"] = 0
                file_item["estimated_parts_delta"] = 0
                if minimum_parts > 1 and required["lines"] > 1:
                    file_item["reason"] = (
                        f"Threshold reached, but the complete source may remain whole within the "
                        f"{engine.SEMANTIC_LINE_OVERSHOOT_PERCENT}% structural line allowance; "
                        "byte and token budgets still fit."
                    )
                else:
                    file_item["reason"] = "Threshold was reached, but all three per-part budgets still fit; the source remains whole."
                file_details.append(file_item)
                continue
            parts = minimum_parts
            file_item["estimated_parts_min"] = tolerant_minimum_parts
            file_item["estimated_parts_max"] = minimum_parts
            file_item["estimated_parts_delta"] = minimum_parts - tolerant_minimum_parts
            file_item["status"] = "split"
            file_item["reason"] = (
                f"Estimated range: {tolerant_minimum_parts}–{minimum_parts} parts. "
                f"The lower end assumes up to {engine.SEMANTIC_LINE_OVERSHOOT_PERCENT}% structural line allowance; "
                f"the upper end enforces the strict line target. Part-count driver: {', '.join(drivers)}."
            )

        split_candidates += 1 if file_item["status"] in {"split", "unverified"} else 0
        if parts <= 0:
            file_details.append(file_item)
            continue
        split_source_bytes += size
        total_parts += parts
        total_parts_min += int(file_item.get("estimated_parts_min", parts))
        total_parts_max += int(file_item.get("estimated_parts_max", parts))
        part_lines = distribute(lines, parts)
        part_bytes = distribute(size, parts)
        part_tokens = distribute(tokens, parts)
        projected_ranges: list[tuple[int, int, int]] = []
        if 0 < lines < parts:
            # Byte/token boundaries may split one original physical line across many parts.
            # Show overlapping source-line spans rather than implausible zero-line fragments.
            for index in range(parts):
                start_line = min(lines, (index * lines) // parts + 1)
                end_line = min(lines, max(start_line, math.ceil((index + 1) * lines / parts)))
                projected_ranges.append((start_line, end_line, end_line - start_line + 1))
        else:
            cursor = 1
            for part_line_count in part_lines:
                start_line = cursor
                end_line = max(start_line, cursor + max(0, part_line_count - 1))
                projected_ranges.append((start_line, end_line, part_line_count))
                cursor += part_line_count

        for index in range(parts):
            start_line, end_line, part_line_count = projected_ranges[index]
            loads = {
                "lines": part_line_count / max_lines,
                "size": part_bytes[index] / max_bytes,
                "tokens": part_tokens[index] / max_tokens,
            }
            highest = max(loads.values())
            limiting = [name for name, ratio in loads.items() if abs(ratio - highest) < 0.02]
            file_item["parts"].append({
                "number": index + 1,
                "start_line": start_line,
                "end_line": end_line,
                "lines": part_line_count,
                "bytes": part_bytes[index],
                "tokens": part_tokens[index],
                "utilization": highest,
                "limiting_budget": " + ".join(limiting),
                "budget_utilization": loads,
            })
        file_details.append(file_item)

    source_mb = total_bytes / (1024 * 1024)
    if extended_context:
        metadata_bytes = (
            total_parts * max(1024, int(settings["context_lines"]) * 160)
            + split_candidates * 12 * 1024
            + 4 * 1024
        )
    else:
        metadata_bytes = total_parts * 600 + split_candidates * 1024 + 1024
    output_mb = (split_source_bytes + metadata_bytes) / (1024 * 1024)
    time_min = 0.25 + source_mb * 0.12 + files * 0.002 + total_parts * 0.008
    time_max = max(time_min + 0.4, 0.60 + source_mb * 0.42 + files * 0.008 + total_parts * 0.025)
    return {
        "files": files,
        "split_candidates": split_candidates,
        "parts": total_parts,
        "parts_min": total_parts_min,
        "parts_max": total_parts_max,
        "parts_delta": math.ceil((total_parts_max - total_parts_min) / 2),
        "max_lines": max_lines,
        "soft_max_lines": soft_max_lines,
        "line_overshoot_lines": soft_max_lines - max_lines,
        "line_overshoot_percent": engine.SEMANTIC_LINE_OVERSHOOT_PERCENT,
        "exact_parts_mode": exact_parts,
        "lines": total_lines,
        "tokens": total_tokens,
        "source_bytes": total_bytes,
        "output_mb": output_mb,
        "time_min": time_min,
        "time_max": time_max,
        "skipped_sensitive": skipped_sensitive,
        "skipped_binary": skipped_binary,
        "skipped_large": skipped_large,
        "skipped_unreadable": skipped_unreadable,
        "scan_errors": scan_report.get("errors", []),
        "incomplete_scan": bool(scan_report.get("errors")),
        "infeasible_files": infeasible_files,
        "files_detail": file_details,
        "sampling_note": (
            "Some files use 64 KiB prefix samples; line and token totals are scaled heuristics. "
            "The part-count range compares strict line limits with a best-case structural allowance; "
            "it is not a statistical confidence interval. Per-part rows use the conservative upper count. "
            "Byte and token limits remain hard constraints. "
            "Per-part rows are balanced planning estimates, not the final semantic/AST partition."
        ),
    }
