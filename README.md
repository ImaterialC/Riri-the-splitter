# Riri Splitter v4

Tujuan: membuat file monolith lebih mudah dibaca AI tanpa membuat pengguna harus mengatur banyak istilah teknis.

## Jalankan

- GUI: double-click run_gui.bat.
- CLI: double-click run_cli.bat, lalu masukkan path file/folder. Path juga bisa di-drag ke launcher.
- Otomasi: run_cli.bat split "D:\Project\src" --preset 2.

Pilih satu file atau seluruh folder. Output otomatis masuk ke .riri_output, terpisah dari source. File asli tidak diubah.

## Lima preset

| Tombol | Nama | Batas per bagian | Cocok untuk |
|---|---|---:|---|
| 1 | Cepat | 400 baris / 48 KB / 6.000 token | inspeksi cepat |
| 2 | Seimbang | 600 baris / 64 KB / 9.000 token | pilihan umum |
| 3 | Konteks luas | 900 baris / 96 KB / 13.500 token | konteks lebih panjang |
| 4 | Monolith | 1.200 baris / 128 KB / 18.000 token | file sangat besar |
| 5 | Debug detail | 300 baris / 32 KB / 5.000 token | penelusuran bug |

Batas token adalah estimasi, bukan tokenizer resmi. Preset dapat dipilih lewat tombol GUI atau angka 1–5 pada CLI.

## Simpan pengaturan

Tekan Simpan pengaturan di GUI atau pilih [S] Simpan di CLI. Sumber, folder output, dan preset terakhir disimpan ke konfigurasi pengguna, bukan ke dalam proyek.

## CLI langsung

~~~bat
run_cli.bat split "D:\Project\src" --preset 2
run_cli.bat split "D:\Project\src\main.py" --preset 5 --dry-run
run_cli.bat verify "D:\Project\.riri_output\main.py.parts"
run_cli.bat join "D:\Project\.riri_output\main.py.parts" -o "D:\Temp\main_restored.py"
run_cli.bat clean "D:\Project\.riri_output"
~~~

Semua opsi engine lanjutan tetap tersedia melalui perintah split --help.

## Persyaratan

- Windows 10/11.
- Python 3.10 atau lebih baru.
- Tkinter untuk GUI (biasanya sudah ikut instalasi Python Windows).
- Tidak membutuhkan package pihak ketiga.

## Integritas dan privasi

Engine memakai analisis struktur untuk bahasa yang didukung, menulis metadata/index di samping bagian source, dan memverifikasi rekonstruksi byte sumber. Folder output yang bukan milik Riri tidak akan ditimpa. Pembersihan hanya menyasar hasil yang ditandai sebagai milik Riri; hasil yang diedit manual dipertahankan.

Periksa secret/API key sebelum membagikan output. Hasil split adalah salinan isi source, sehingga secret yang ada di source juga dapat ikut tersalin. File sensitif bawaan dilewati kecuali opsi engine --include-sensitive dipakai secara eksplisit.

## Catatan

GUI memakai Tkinter bawaan. Jika Python terpasang tanpa Tkinter, gunakan CLI. Launcher GUI mencoba pyw / pythonw; launcher CLI mempertahankan exit code proses Python.
