# AI Code Slices — External AI Auditor Evaluation

**Repository:** ImaterialC/Misora-Editor  
**Branch:** A  
**Commit reviewed:** `1f2fd8d3c475e9575ec71994db576c7a283c31e2`  
**Evaluation date:** December 8, 2026

## 1. Upon first viewing the repository contents, did you immediately notice the `ai-code-slices/` folder and understand its purpose?

No, not immediately.

I eventually noticed `ai-code-slices/` when retrieving the recursive repository tree. However, I initially treated it as another documentation or generated-data directory rather than recognizing it as a dedicated AI code-navigation and context-management system.

The directory name provided a hint, but I did not investigate it before beginning the audit.

This is an important failure because the folder was specifically designed to help AI agents inspect large source files without consuming excessive context.

My initial discovery process was therefore unsuccessful.

## 2. Did you open `ai-code-slices/00_MAP.md` and `AI_CODE_SLICES.md` before reading the source code?

No. I did not.

My actual workflow was:

1. Opened `README.md`.
2. Retrieved the recursive repository tree.
3. Started inspecting canonical source files, including `core/bundle_io.py`, `core/story_ast.py`, `core/undo_journal.py`, and `misora.py`.
4. Inspected selected documentation and regression tests.
5. Completed the audit without using the code-slice navigation system.

Why did I skip it?

I followed the conventional repository-auditing approach: README → repository structure → source files → tests.

However, I discovered an important documentation-discovery problem when examining the entrypoint instructions afterward.

`README.md` directs AI agents to start with `AGENTS.md`, `PROJECT_STATE.md`, and the AI Context Router.

`AGENTS.md` also provides an explicit starting procedure, but it does not mention `AI_CODE_SLICES.md` or the `ai-code-slices/` directory.

Consequently, an AI agent following the documented workflow correctly has no explicit reason to discover this additional navigation system.

The `AI_CODE_SLICES.md` file itself says to start with `ai-code-slices/00_MAP.md`, but nothing in the main documentation directs the agent to that entrypoint.

I consider this a genuine discoverability weakness, not simply an AI failure.

I should have investigated the directory when I encountered it in the repository tree. Nevertheless, the repository's own agent onboarding instructions could do a better job of ensuring that happens.

## 3. How helpful is the `ai-code-slices/` structure for an AI with a limited context window?

My assessment is that the structure is potentially very useful, particularly when auditing large Python files such as `misora.py`.

The individual components have different levels of usefulness.

**A. `AI_CODE_SLICES.md` — Useful entrypoint, but insufficiently integrated**

Its purpose is immediately understandable once opened. It establishes that the directory contains a pre-sliced source mirror and symbol index.

Its main weakness is that it provides very little practical guidance beyond directing the agent to the map.

It should also be referenced from the main AI onboarding documentation.

**B. `00_MAP.md` — One of the most valuable components**

This is arguably the most important navigation document.

It provides:
- The list of split source files.
- Canonical source paths.
- Original line counts and approximate token counts.
- Partition counts.
- Links to individual indexes.
- The splitting budgets.
- Excluded directories.
- Source snapshot information.
- A two-hop navigation procedure.

I particularly appreciate the fact that it distinguishes split files from mapped but unsplit files.

That distinction prevents an AI from repeatedly searching for partitions that do not exist.

The source freshness information is also useful. I checked the commit relationship: branch A is exactly one commit ahead of the recorded `Base HEAD`, and that commit adds the code-slice documentation and files rather than changing the application source. Therefore, the slices are aligned with the source baseline for this branch.

That is a good implementation of snapshot provenance.

**C. Individual `index.md` files — Probably the most useful component during an actual audit**

These indexes provide the missing connection between a source file and its partitions.

For example, `ai-code-slices/03_misora/index.md` identifies:

- `misora.py` as a 13,504-line source file.
- Its 25 partitions.
- The original line range of each partition.
- Approximate token consumption.
- The classes and functions contained in each partition.
- The relevant partition for a particular function.
- Cross-partition class information.

This is particularly helpful.

Instead of loading a 170,000-token source file, an AI can locate a specific function and inspect a partition of approximately 5,000–8,000 tokens.

That is a meaningful improvement for context efficiency.

**D. Symbol catalog — Valuable, but potentially expensive**

The symbol catalog is helpful for locating functions and understanding where they are declared.

However, large catalogs can themselves become expensive to load.

For example, the `misora.py` index contains hundreds of symbol entries.

There is also an important limitation: it explicitly omits nested inner functions. The index reports 31 omitted nested declarations for `misora.py`.

This matters because local functions and callbacks can contain important application behavior, particularly in asynchronous workflows and Tkinter event handling.

I would prefer nested functions to be indexed in a separate, optional section rather than omitted entirely.

**E. `packs/` — Not available in the inspected branch**

I searched the complete recursive tree of branch A and could not find an `ai-code-slices/packs/` directory.

Therefore, I cannot honestly evaluate its implementation or usefulness.

If task-specific packs are planned, I believe they could be useful for combining related source partitions into focused auditing units. However, they should be generated from the canonical slices rather than maintained as independent copies.

**Overall assessment:**

The map and individual indexes are the strongest components. The partitions provide the actual context-saving benefit, while the symbol catalog improves navigation.

The biggest inefficiency is that an AI could still waste tokens loading large indexes unnecessarily instead of searching for a specific symbol first.

I would recommend a workflow of:

`00_MAP.md → relevant index.md → specific symbol → relevant partition → canonical source verification when needed`

This is considerably more efficient than reading every index and every partition.

## 4. What are the most apparent drawbacks of the splitter system itself, and what improvements are needed?

I see several improvements worth considering.

**A. Discoverability is the biggest weakness.**

The splitter is not integrated into the primary AI onboarding instructions.

An external AI can inspect the repository, notice the folder, and eventually understand its purpose. However, it should not require the AI to independently discover a specialized navigation system.

Suggested improvement:

- Add `AI_CODE_SLICES.md` to the AI-related documentation section of `README.md`.
- Reference it from `AGENTS.md`.
- Explicitly explain when to use the slices.
- Provide a clear rule for large source files: inspect the map and relevant index before loading an entire source file.

**B. The regeneration and validation workflow is insufficiently documented.**

I could not find a tracked Riri/splitter generator or a documented command for regenerating the partitions.

There is `tools/generate_symbol_index.py`, but that generates the separate global AST symbol index. It is not the code-slice generator.

This creates a maintenance risk.

When application source changes, someone must ensure that:
- The correct files are partitioned again.
- Original line ranges are updated.
- Symbol indexes are regenerated.
- Token estimates are refreshed.
- No partition is missing or duplicated.
- All generated partitions correspond exactly to the canonical source.

I recommend providing a deterministic generator and a verification mode, such as:

`python tools/split_code_slices.py --check`

The actual command name is unimportant. What matters is that regeneration and verification become reproducible.

Ideally, CI should detect stale slices whenever the source files they represent change.

**C. Original line numbering could be made safer.**

The current system starts each partition at local line 1.

The original line range is provided in the partition filename and `index.md`.

This works, but it introduces an additional mental operation when an AI needs to cite a source line.

For example, an AI reading `17_L8662-9164.py.txt` must remember that local line 100 corresponds to original line 8761.

This creates opportunities for inaccurate line references.

Suggested improvement:

Include a very small metadata header in each partition containing:

- Canonical source path.
- Original starting line.
- Original ending line.
- Base commit.
- Source fingerprint.

Alternatively, provide a more explicit original-line mapping mechanism.

The additional metadata cost would be negligible compared with the benefit of reducing citation mistakes.

**D. Partition boundaries should preserve useful structural context.**

Line-based partitioning is straightforward and predictable, but Python classes and methods can span multiple partitions.

For example, `StoryDocument` in `core/story_ast.py` crosses the two partitions.

The index already identifies this cross-part relationship, which is helpful.

However, I would like the splitter to preserve more information about structural continuity.

Possible improvements:

- Prefer AST-aware boundaries where practical.
- Identify classes and methods spanning multiple partitions.
- Include a small boundary-context summary.
- Explicitly identify when a function begins in one partition and ends in another.

I would not recommend making every partition overlap substantially. That would introduce unnecessary duplicated tokens.

**E. Nested function indexing should be improved.**

The omission of nested functions is a noticeable limitation.

Nested functions often contain callbacks, worker implementations, and local transaction logic.

Those are exactly the kinds of things an AI auditor might need to examine.

I recommend adding a separate nested-symbol catalog with the enclosing function, original line range, and partition reference.

This can remain optional so that ordinary navigation does not become excessively expensive.

**F. The instructions should clarify when slices are preferred over full-source access.**

One instruction in `00_MAP.md` currently permits:

"Read canonical source files directly when full-file access is available."

This is reasonable from a source-authority perspective, but ambiguous from a context-management perspective.

An AI may interpret it as permission to ignore the slices entirely.

I recommend distinguishing two situations:

- Large source files: use the map, index, and relevant partitions as the primary navigation method.
- Small source files or narrowly scoped verification: inspect canonical source directly.

Canonical source must remain authoritative, but that does not mean it should always be loaded in its entirety.

## 5. If folder and partition filenames were shortened significantly, would I still navigate them?

I would recommend against significant shortening.

The current naming convention is actually useful.

For example:

`12_ui__mixins__mtl_drawer/`

communicates the source directory and filename.

And:

`01_L1-574.py.txt`

communicates the partition sequence and original line range.

This is meaningful information, not merely decorative naming.

If those names were shortened to something like:

`12_mtl/`

and:

`01.txt`

I could still navigate them after consulting the index, but I would lose important contextual information from the directory tree itself.

This would make discovery less intuitive, particularly when several AI agents inspect the repository independently.

The current convention also reduces ambiguity when different files have similar names.

My recommendation is:

- Preserve the numeric ordering.
- Preserve enough of the canonical source path to identify the module.
- Preserve the partition number.
- Preserve the original line range.
- Avoid opaque abbreviations that require consulting another document to understand their meaning.

Moderate shortening is acceptable if the mapping remains explicit and unambiguous, but aggressive shortening would be counterproductive.

## Final Verdict

My evaluation is that `ai-code-slices/` has a useful architecture and addresses a real limitation of AI-assisted code auditing: large source files can exceed practical context budgets.

The `00_MAP.md` and per-file indexes are particularly valuable. The partition sizes also appear reasonable for targeted inspection.

However, I did not use the system during my actual audit. That is a significant negative finding about its discoverability and integration into the repository's AI onboarding workflow.

I would prioritize the improvements in this order:

1. **Discoverability:** Integrate the code-slice entrypoint into README and AGENTS instructions.
2. **Reproducibility:** Provide a tracked generator and automated freshness validation.
3. **Symbol coverage:** Index nested functions and callbacks.
4. **Citation reliability:** Make original line mapping more explicit.
5. **Structural navigation:** Improve cross-partition context.
6. **Naming:** Preserve descriptive paths rather than shortening them aggressively.
7. **Packs:** Introduce task-specific packs only if there is a clear use case and a mechanism to prevent duplicated, stale content.

My most important recommendation is not to redesign the entire splitter.

The underlying navigation concept is useful. The priority should be ensuring that independent AI auditors actually discover it, understand when to use it, and can trust that its contents match the source code.

An AI optimization system that works well only after someone explicitly tells the AI to use it still has an onboarding problem.