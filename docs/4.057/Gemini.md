# AI Auditor Evaluation Feedback — `ai-code-slices/` (Riri v2.1)
Target audited: `ImaterialC/Misora-Editor` branch `A` (commit `1f2fd8d3`, Base HEAD `3216132`)

## 1. Initial Discovery & Comprehension
Yes. On the very first listing of the repository root, both `AI_CODE_SLICES.md` and `ai-code-slices/` were immediately noticeable—especially next to `misora.py` (634 KB)—and their purpose (pre-partitioned mirrors of oversized source files for bounded-context AI review) was self-evident from the naming alone.

That said, discoverability still relies on the auditor inspecting the root directory and deciding to open `AI_CODE_SLICES.md` alongside `README.md`, `AGENTS.md`, and `PROJECT_STATE.md`. If an AI agent is instructed to start with `AGENTS.md` or `README.md` and jump straight into `core/` or `ui/`, it could easily bypass `ai-code-slices/` unless a prominent pointer appears at the top of both files.

## 2. Workflow Order (`AI_CODE_SLICES.md` & `00_MAP.md` First?)
Yes—mostly. I listed `ai-code-slices/` and attempted to open `AI_CODE_SLICES.md` and `ai-code-slices/00_MAP.md` before reading source code, though in the same initial parallel batch I also listed `core/` and `ui/` and requested `PROJECT_STATE.md` and `core/security.py`.

One practical caveat from this specific GitHub MCP environment: single-file `get_file_contents` calls returned only a download confirmation stub rather than raw text, so I actually read `AI_CODE_SLICES.md`, `ai-code-slices/00_MAP.md`, the per-file `index.md` files, and the `.py.txt` slices via `get_commit(detail="full_patch")` on `1f2fd8d3`. Once I had `00_MAP.md`, I strictly followed the intended two-hop workflow (`00_MAP.md` -> `<folder>/index.md` -> targeted slices such as `03_misora/17_L8662-9164.py.txt` and `03_misora/21_L10722-11241.py.txt`) rather than reading monoliths sequentially.

## 3. Usefulness vs. Token Inefficiency
First, a factual note: there was **no `packs/` folder** in `ai-code-slices/` on branch `A`—only `00_MAP.md` and `01_core__story_ast/` through `17_ui__widgets/`. I therefore cannot evaluate `packs/` from actual usage.

**Most useful parts:**
- **Per-file `index.md` symbol catalogs with `Orig Lines` and slice mappings:** By far the highest-value component. For the 13,504-line `misora.py`, reading the 293-line `03_misora/index.md` allowed jumping directly to high-risk kernels (`on_save`, `on_replace_all`, `_apply_delta`, `_teardown_app_resources`, `_poll_mtl_queue`) while skipping ~18 slices of UI boilerplate.
- **`00_MAP.md` split-file table (lines, KB, slice count):** Gives an immediate complexity heatmap of the codebase in ~70 lines.
- **AST-aware splitting + `L<start>-<end>` in filenames:** Avoiding mid-function splits and encoding the original line span in the filename makes targeted retrieval reliable.

**Redundant or token-inefficient parts:**
- **Duplicated header rules:** `AI_CODE_SLICES.md` and the top of `00_MAP.md` repeat essentially the same instructions (untrusted data boundary, `Orig Lines` rule, source-of-truth note).
- **Verbose Markdown links & repeated boilerplate in `index.md`:** In `03_misora/index.md`, every one of ~250 symbol rows repeats `MisoraApp.`, `` `function` ``, and a full Markdown link like `[17](17_L8662-9164.py.txt)`. Since the slice table at the top of `index.md` already maps `# -> filename`, plain slice numbers (`17`, `2-25`), shorter kind tags (`fn`/`cls`), or grouping methods under their class heading would save a noticeable chunk of index tokens.
- **Redundant `Cross-part` table:** The `Cross-part` section at the bottom of `index.md` duplicates span data already shown in the `Symbols` table (`Slices` column `1–25`).

## 4. Apparent Drawbacks of the Splitter System & Recommended Improvements
1. **No original line-number anchors inside `.py.txt` slices (biggest practical friction):**
   - *Drawback:* The instructions strictly require citing original repository line numbers, yet slices start at local line `1` with zero line-number markers—solely to preserve byte-exact concatenation. When auditing a bug 400 lines into `17_L8662-9164.py.txt`, an AI has to mentally add offsets from `8662`, which frequently causes 10–30 line citation drift.
   - *Improvement:* Reconsider whether byte-exact concatenation of slices is actually necessary when the canonical source files already exist in the same repo. If byte-exactness can be dropped, prefix lines (or insert periodic `# @L8700` anchors, or at minimum provide line numbers in an audit-oriented mode). If byte-exactness must remain, consider adding exact symbol start/end lines for nested helpers too so auditors can anchor off nearby symbols.
2. **Missing enclosing context in slices `02..NN`:**
   - *Drawback:* Slices after part 1 begin mid-class (indented 4 spaces) with no visibility into module imports, constants, or class base classes. Auditing `03_misora/17_L8662-9164.py.txt` still required loading slice `01` to verify imported symbols and helpers.
   - *Improvement:* Either list key file-level imports/class bases in `index.md` (compactly, ~10–20 lines), or include a tiny non-code metadata summary in `index.md` so auditors do not need an extra slice fetch just to verify imports.
3. **Blind spot on "unsplit" medium-sized files (300–754 lines):**
   - *Drawback:* `00_MAP.md` lists 34 unsplit files (`core/xunity_sync.py` at 754L, `core/script_codec.py` at 586L, `ui/dialogs/debug_console.py` at 582L, `core/xuat_index.py` at 565L, `core/bundle_io.py` at 465L, `core/mtl_engine.py` at 466L, etc.)—likely because the splitter requires *both* `threshold_lines=300` AND `threshold_bytes=32768` to split—yet provides **zero symbol index** for them. Any AI leaning on `ai-code-slices/` gets rich navigation for the 17 split files and blind navigation for the remaining 34 core modules.
   - *Improvement:* Generate symbol indices (even a single combined `unsplit_symbols.md` or brief per-file symbol summaries) for unsplit files above ~200 lines, or lower the split threshold to trigger on lines OR bytes rather than both.
4. **No one-line responsibility blurb in `00_MAP.md`:**
   - *Drawback:* `00_MAP.md` only shows filenames and sizes, forcing auditors to guess what `ui/pa01_layout.py` vs. `ui/mixins/chrome.py` vs. `ui/mixins/panels.py` own before opening their indices.
   - *Improvement:* Extract the first line of each module's docstring into a compact `Summary` column in `00_MAP.md`.
5. **Unstable numeric folder prefixes (`01_`..`17_`) & repo bloat:**
   - *Drawback:* Prefixing folders with `01_`..`17_` causes mass renames whenever a new file crosses the threshold. Committing 34k+ lines of mirrored `.py.txt` files also inflates diffs and risks polluting `git grep` / GitHub code search with duplicate hits if merged onto a default branch.
   - *Improvement:* Drop numeric prefixes on folders (alphabetical sorting already orders `core__story_ast` deterministically), keep slices isolated on dedicated audit/review branches (as done on branch `A`) or mark them `linguist-generated=true` in `.gitattributes` to suppress PR diff noise, and explicitly link `AI_CODE_SLICES.md` from the first 10 lines of `AGENTS.md` and `README.md` so other AI auditors discover it automatically.

## 5. Shortening Folder Tree Names & Partition File Names — Good or Bad Idea?
**Shortening them aggressively is a bad idea; trimming only redundant parts is good.**

- **Why heavy shortening hurts:**
  - In the current design, `01_core__story_ast` through `17_ui__widgets` encodes both the directory path and module name in a single flat directory listing. That means one `ls` / `get_file_contents("ai-code-slices")` call gives an AI a full map of every large module immediately. If folders were shortened to opaque names (e.g., `s01/`, `d03/`, or heavily truncated acronyms like `u_m_asv/`), an AI browsing the repo would either overlook them as opaque artifacts or be forced into an extra lookup against `00_MAP.md` on every single file.
  - Likewise, keeping `L<start>-<end>` in slice filenames (`17_L8662-9164.py.txt`) is genuinely valuable for line-number verification and self-orientation. Shortening them to `17.txt` or `p17.txt` strips high-signal metadata and increases citation mistakes.
- **What actually makes sense to shorten or adjust:**
  - **Remove the numeric folder prefix (`01_`..`17_`):** `core__story_ast/` and `ui__mixins__all_script_view/` are already shorter, cleaner, deterministically sorted, and immune to renumbering churn—while preserving the flat 1-hop directory listing advantage for GitHub/MCP tools (which is actually preferable to deeply nested `ai-code-slices/ui/mixins/all_script_view/` when each directory level costs an API call).
  - **Optionally shorten `.py.txt` to `.txt`** only if brevity is a hard constraint, though `.py.txt` is already compact and clearly communicates both the original language and the fact that the slice is a non-executable text mirror.
