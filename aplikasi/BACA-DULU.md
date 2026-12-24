# Aplikasi kamu

Project Expo ini milik kamu dan bebas diubah. KiosPanel hanya mem-build isinya.

| Yang mau diubah | Tempatnya |
|---|---|
| Alamat website, warna bilah atas | `config.json` |
| Nama, versi, ID aplikasi, layar pembuka | `app.json` |
| Ikon | `assets/icon.png` dan `assets/icon-android.png`, ukuran 1024x1024 |
| Tampilan dan cara kerja | `App.js` |

`statusBar` di `config.json` berisi `light` untuk tulisan putih atau `dark` untuk tulisan hitam.

## Izin HP

Tambahkan hanya yang dipakai website kamu, di `app.json`.

| Izin | `android.permissions` | `ios.infoPlist` |
|---|---|---|
| Lokasi | `ACCESS_COARSE_LOCATION`, `ACCESS_FINE_LOCATION` | `NSLocationWhenInUseUsageDescription` |
| Kamera | `CAMERA` | `NSCameraUsageDescription`, `NSPhotoLibraryUsageDescription` |
| Mikrofon | `RECORD_AUDIO`, `MODIFY_AUDIO_SETTINGS` | `NSMicrophoneUsageDescription` |

Isi `ios.infoPlist` adalah kalimat alasan yang dibaca pengguna iPhone.

## Setelah mengubah

1. Backup panel ke GitHub.
2. Buka tab Aplikasi, tekan Build.

Fitur lain seperti kunci sidik jari, blokir screenshot, atau notifikasi bisa ditambahkan sendiri atau minta AI Agent.
