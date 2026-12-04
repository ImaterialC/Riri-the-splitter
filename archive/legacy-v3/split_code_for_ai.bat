@echo off & chcp 65001 >nul & py -3.12 -x "%~f0" %* & pause & exit /b
import ast
import hashlib
import sys
from pathlib import Path

DEFAULT_TARGET_FILE = Path(r"D:\Misora-Editor\misora.py")
DEFAULT_MAX_LINES = 1500


def collect_safe_split_points(source_text: str, total_lines: int) -> tuple[list[int], list[tuple[int, str]]]:
    boundaries = {1}
    symbols = []
    try:
        tree = ast.parse(source_text)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ln = node.decorator_list[0].lineno if node.decorator_list else node.lineno
                boundaries.add(ln)
                symbols.append((ln, f"def {node.name}"))
            elif isinstance(node, ast.ClassDef):
                ln = node.decorator_list[0].lineno if node.decorator_list else node.lineno
                boundaries.add(ln)
                symbols.append((ln, f"class {node.name}"))
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        c_ln = child.decorator_list[0].lineno if child.decorator_list else child.lineno
                        boundaries.add(c_ln)
                        symbols.append((c_ln, f"{node.name}.{child.name}"))
    except SyntaxError:
        for i, ln in enumerate(source_text.splitlines(), 1):
            if not ln.strip():
                boundaries.add(i)

    boundaries.add(total_lines + 1)
    symbols.sort(key=lambda x: x[0])
    return sorted(boundaries), symbols


def partition_by_max_lines(boundaries: list[int], total_lines: int, max_lines: int) -> list[tuple[int, int]]:
    ranges = []
    cur_start = 1
    while cur_start <= total_lines:
        target_end = min(total_lines, cur_start + max_lines - 1)
        if target_end >= total_lines:
            ranges.append((cur_start, total_lines))
            break
        candidates = [b for b in boundaries if cur_start < b <= target_end + 1]
        if candidates:
            next_start = candidates[-1]
        else:
            later = [b for b in boundaries if b > cur_start]
            next_start = later[0] if later else (total_lines + 1)
            if (next_start - cur_start) > int(max_lines * 1.5):
                next_start = target_end + 1
        ranges.append((cur_start, next_start - 1))
        cur_start = next_start
    return ranges


def partition_by_num_parts(boundaries: list[int], total_lines: int, num_parts: int) -> list[tuple[int, int]]:
    num_parts = max(1, min(num_parts, total_lines))
    if num_parts == 1:
        return [(1, total_lines)]
    ranges = []
    cur_start = 1
    for p in range(1, num_parts):
        remaining_lines = total_lines - cur_start + 1
        remaining_parts = num_parts - p + 1
        ideal_next = cur_start + round(remaining_lines / remaining_parts)
        candidates = [b for b in boundaries if cur_start < b <= total_lines]
        next_start = min(candidates, key=lambda b: abs(b - ideal_next)) if candidates else ideal_next
        next_start = max(cur_start + 1, min(next_start, total_lines))
        ranges.append((cur_start, next_start - 1))
        cur_start = next_start
    if cur_start <= total_lines:
        ranges.append((cur_start, total_lines))
    return ranges


def split_file(src_path: Path, out_root: Path, mode: str, value: int):
    raw_bytes = src_path.read_bytes()
    src_sha = hashlib.sha256(raw_bytes).hexdigest()
    source_text = raw_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    all_lines = source_text.splitlines()
    total_lines = len(all_lines)

    boundaries, symbols = collect_safe_split_points(source_text, total_lines)
    ranges = partition_by_num_parts(boundaries, total_lines, value) if mode == "parts" else partition_by_max_lines(boundaries, total_lines, value)

    out_dir = out_root / f"{src_path.stem}_parts"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f"{src_path.stem}_part*"):
        try:
            old.unlink()
        except OSError:
            pass

    index_lines = [
        f"# SPLIT INDEX: `{src_path.name}` ({total_lines}L, {len(raw_bytes):,}B, SHA:`{src_sha[:16]}`)",
        "",
        "| Part | File | Orig Lines | Count | Bytes | Symbols |",
        "| :---: | :--- | :---: | ---: | ---: | :--- |",
    ]

    total_parts = len(ranges)
    for idx, (start_ln, end_ln) in enumerate(ranges, 1):
        part_syms = [(ln, name) for ln, name in symbols if start_ln <= ln <= end_ln]
        part_filename = f"{src_path.stem}_part{idx:02d}_L{start_ln:05d}-L{end_ln:05d}{src_path.suffix}"
        part_path = out_dir / part_filename

        # Compact token-lean header (keeps exact original line range & symbol map without bloat)
        sym_inline = ", ".join(f"L{ln}:{name}" for ln, name in part_syms)
        header_lines = [
            f"# {src_path.name} PART {idx:02d}/{total_parts:02d} | ORIG L{start_ln}-L{end_ln}/{total_lines} | SHA:{src_sha[:12]}",
            f"# SYMS: {sym_inline}" if sym_inline else "# SYMS: (top-level)",
            "",
        ]
        code_slice = all_lines[start_ln - 1 : end_ln]
        part_bytes = ("\n".join(header_lines + code_slice) + "\n").encode("utf-8")
        part_path.write_bytes(part_bytes)

        sample_syms = ", ".join(f"`{name}`(L{ln})" for ln, name in part_syms[:6])
        if len(part_syms) > 6:
            sample_syms += f" (+{len(part_syms) - 6})"
        index_lines.append(
            f"| {idx:02d}/{total_parts:02d} | `{part_filename}` | `L{start_ln}-{end_ln}` | {end_ln - start_ln + 1} | {len(part_bytes):,} | {sample_syms or '-'} |"
        )

    index_path = out_dir / f"00_INDEX_{src_path.stem}.md"
    index_path.write_text("\n".join(index_lines) + "\n", encoding="utf-8", newline="\n")
    return out_dir, index_path, total_parts, total_lines


def main():
    script_dir = Path(__file__).resolve().parent
    out_root = script_dir / "Misora-Reference"

    if len(sys.argv) > 1:
        src_path = Path(sys.argv[1]).resolve()
    else:
        print("=" * 60)
        print("  SMART CODE SPLITTER FOR AI (AST METHOD-SAFE)")
        print("=" * 60)
        default_hint = str(DEFAULT_TARGET_FILE) if DEFAULT_TARGET_FILE.exists() else ""
        prompt = f"Path file [Enter = {default_hint}]: " if default_hint else "Path file: "
        raw_in = input(prompt).strip().strip('"')
        src_path = Path(raw_in).resolve() if raw_in else DEFAULT_TARGET_FILE

    if not src_path.is_file():
        print(f"[ERROR] File tidak ditemukan: {src_path}")
        return

    mode = "max_lines"
    value = DEFAULT_MAX_LINES
    if sys.stdin.isatty():
        print("\n[1] Maks baris/bagian (default 1500)  [2] Jumlah bagian tetap")
        m_choice = input("Mode [Enter=1]: ").strip()
        if m_choice == "2":
            mode = "parts"
            p_in = input("Jumlah bagian [Enter=8]: ").strip()
            value = int(p_in) if p_in.isdigit() and int(p_in) >= 2 else 8
        else:
            l_in = input(f"Maks baris [Enter={DEFAULT_MAX_LINES}]: ").strip()
            value = int(l_in) if l_in.isdigit() and int(l_in) >= 300 else DEFAULT_MAX_LINES
    elif len(sys.argv) > 2:
        value = int(sys.argv[2])

    out_dir, index_path, total_parts, total_lines = split_file(src_path, out_root, mode, value)
    print(f"\n[OK] `{src_path.name}` ({total_lines}L) -> {total_parts} parts di: {out_dir}")
    print(f"[OK] Index: {index_path}")


if __name__ == "__main__":
    main()
