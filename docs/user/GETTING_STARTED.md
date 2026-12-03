# Getting Started

This guide covers the normal desktop workflow. For exact limits, output schemas, and maintenance behavior, see the [technical specification](../technical/SPECIFICATION.md).

## 1. Install and open

Use Windows 10 or 11 with Python 3.10 or newer. Install Python with **Tkinter** enabled; no third-party Python package is required.

Open `run_gui.vbs` to start the desktop interface. Use `run_gui.bat` when you prefer a visible command wrapper. To create a desktop shortcut with the Riri icon, double-click `Create Riri Shortcut.vbs` once; keep the repository folder in place so the shortcut can find the launcher and icon. For a terminal workflow, run `run_cli.bat --help` from the repository.

You can drag one source file or one project folder onto `run_gui.bat`. In the open window, drop one file or folder anywhere in the application. Riri processes one source selection at a time.

## 2. Choose the source and destination

- **Source:** choose one source file or a project folder. For a folder, choose whether to include nested folders and filter by the listed extensions.
- **Output folder:** choose the parent directory for generated results. Riri creates a separate `<source>_part` folder for each source file. The optional subfolder setting adds a container such as `part` before those result folders.

The source is not modified. Keep the output somewhere convenient to inspect or share.

## 3. Review settings

For most projects, start with **Maximum budgets**. The configured line count is the normal target; byte and estimated-token limits are hard ceilings. **Exact parts per file** is useful when you need a fixed number of chunks, but the request may be infeasible when the selected budgets require more parts.

Use **Estimate** before a large split. It reports eligible files, likely part counts, estimated size and tokens, and a runtime range. Estimates for larger files are based on a sample and scaling, so they are planning guidance—not exact tokenizer or runtime guarantees.

**Dry Run** previews source selection and output placement without writing parts. It is optional, but useful when scanning a large folder or changing ignore patterns.

## 4. Generate and navigate

Choose **Split Now**. The activity tab reports progress and phase timing. When generation finishes, open the output folder and start with the project-level `INDEX.md` when one is present; then open the per-source `INDEX.md` and follow its links to the relevant part files.

Compact mode keeps output focused on source parts and navigation. Enable **Generate extended AI context (V4)** in the profile settings only when the additional per-part context notes and AI guide are useful.

Do not routinely load machine-only integrity metadata into an AI prompt. It exists so Riri can verify, join, cache, and safely clean generated output.

## 5. Verify, join, and clean

- **Verify Parts** checks generated parts and integrity metadata.
- **Join Parts** reconstructs the original source file from its ordered parts.
- **Clean Output** removes only unchanged Riri-owned generated results. Edited parts, extra user files, and unowned folders are preserved.

The five project profiles keep independent source paths, output locations, budgets, and scan options. Use **Save Profile** to persist the active profile immediately. Profiles are stored in your user configuration directory, not inside the project being split.

## Command-line examples

Run these from the repository root in a Windows command prompt:

```bat
launchers\run_cli.bat split "D:\Project" -o "D:\ProjectOutput"
launchers\run_cli.bat split "D:\Project" -o "D:\ProjectOutput" --dry-run
launchers\run_cli.bat verify "D:\ProjectOutput\main_part"
launchers\run_cli.bat join "D:\ProjectOutput\main_part" -o "D:\Temp\main_restored.py"
launchers\run_cli.bat clean "D:\ProjectOutput"
launchers\run_cli.bat --help
```

For the complete command and output contract, see the technical specification.
