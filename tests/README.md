# Test suite

Run from the repository root in PowerShell:

```powershell
$env:PYTHONPATH = "src"
py -3 -m unittest discover -s tests -v
```

CI compiles the application package and runs the same suite on Windows and Linux.
