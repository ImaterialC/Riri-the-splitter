# AI Code Splitter 3.1.0 — Single-file Windows edition

Versi ini mengembalikan workflow interaktif v1/v2 sambil mempertahankan engine byte-preserving v3.0. Program didistribusikan sebagai **satu file `.bat`**; Python engine tertanam di dalamnya.

## UI/UX yang dipulihkan

- **Double-click** membuka workflow interaktif.
- Pilih source berupa **folder (scan rekursif)** atau **satu file**.
- Source dapat dipilih melalui dialog Browse (Tkinter), atau dimasukkan sebagai path manual.
- Pilih **output folder** secara eksplisit; default-nya `.ai_code_splitter` di samping source/root.
- Pilihan tindakan: **Split**, **Dry-run preview**, **Clean generated results**, atau ganti source/output.
- Pilihan strategi split: **berdasarkan batas maksimum** atau **jumlah part tetap** seperti v2; batas baris/byte/token tetap berlaku pada kedua strategi.
- **Drag-and-drop** satu file atau folder ke `.bat` akan membuka wizard dengan source tersebut sudah terpilih.
- Mode CLI tetap tersedia untuk otomasi.

## Menjalankan

### Cara mudah

Double-click `AI_Code_Splitter_v3.1_SingleFile.bat`, kemudian ikuti wizard.

### Drag-and-drop

Seret satu file source atau satu folder repository ke file `.bat`. Wizard akan menampilkan path tersebut; tekan Enter untuk menggunakannya.

### Command Prompt

```bat
AI_Code_Splitter_v3.1_SingleFile.bat split "D:\Projects\Misora-Editor" -o "D:\Projects\Misora-AI-Split"
AI_Code_Splitter_v3.1_SingleFile.bat split "D:\Projects\Misora-Editor\misora.py" -o "D:\Projects\Misora-AI-Split"
AI_Code_Splitter_v3.1_SingleFile.bat split "D:\Projects\Misora-Editor" --dry-run
AI_Code_Splitter_v3.1_SingleFile.bat split "D:\Projects\Misora-Editor" --parts 4
AI_Code_Splitter_v3.1_SingleFile.bat verify "D:\Projects\Misora-AI-Split\misora.py.parts"
AI_Code_Splitter_v3.1_SingleFile.bat join "D:\Projects\Misora-AI-Split\misora.py.parts" -o "D:\Temp\misora_restored.py"
AI_Code_Splitter_v3.1_SingleFile.bat clean "D:\Projects\Misora-AI-Split"
```

Untuk `join`, part yang diedit manual ditolak secara default. Gunakan `--allow-modified` hanya jika perubahan itu memang disengaja.

## Default budget

- 600 physical lines per part
- 64 KiB per part
- sekitar 9.000 estimated tokens per part (heuristik, bukan tokenizer resmi)
- split threshold: 300 lines atau 32 KiB
- 24 neighboring context lines

Nilai ini bisa diubah di wizard atau melalui opsi CLI.

## Persyaratan

- Windows dengan Python 3.10+. Launcher mencoba `py -3` terlebih dahulu, lalu fallback ke perintah `python`.
- Tkinter disarankan untuk dialog Browse. Jika dialog tidak tersedia, masukkan path secara manual.
- Tidak membutuhkan package pihak ketiga.

## Keamanan dan integritas

- Source asli tidak dimodifikasi.
- Part source hanya berisi byte source asli; metadata dan konteks AI berada di sidecar.
- Output ditulis secara staged/atomic dan diverifikasi sebelum dipublikasikan.
- Clean hanya menghapus direktori part yang memiliki manifest kepemilikan; perubahan manual dipertahankan kecuali user secara eksplisit mengizinkan penghapusan.
- Output menggandakan isi source. Periksa kemungkinan secret/API key sebelum membagikan atau commit hasilnya.

## Catatan kompatibilitas

Python memakai AST saat source valid. Parser bahasa lain menggunakan scanner khusus/lexical dan tidak setara parser compiler penuh. Estimasi token bersifat perkiraan.
