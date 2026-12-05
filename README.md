# CrazyDimageScanElite5400

A macOS terminal application for digitizing 35 mm film on the original Minolta DiMAGE Scan Elite 5400 (FS-V4, USB ID `0686:400e`). This model has a front focus dial and accepts a four-slide or six-frame film holder. The driver targets the original 5400. The 5400 II uses different hardware.

For manuals, service drawings, part numbers, USB checks and help with a stuck holder, see the [technical and repair reference](docs/5400-service-reference.md) or its [printable offline PDF](docs/5400-service-reference.pdf).

## Original Minolta manuals

- [DiMAGE Scan Elite 5400 hardware manual (PDF)](Scanner%20Files/Official%20Minolta/Hardware%20manual.pdf)
- [DiMAGE Scan Utility software manual (PDF)](Scanner%20Files/Official%20Minolta/Software%20manual.pdf)
- [DiMAGE Scan Elite 5400 service manual, model 2890 (PDF)](Scanner%20Files/Official%20Minolta/Service%20manual%202890.pdf)

All three PDFs are included for offline use. To verify them, run `shasum -a 256 -c docs/minolta-manuals.sha256` from the project root.

## Offline repair library

The [repair library](docs/repair-library/) includes component datasheets, photographs of the holders and lens assembly, optical test scans, and guides to color profiling and USB diagnostics. The [original Minolta manuals](docs/Official%20Minolta/) are also available as individual PDFs.

[Download the project ZIP](https://github.com/kekefreedog/CrazyDimageScanElite5400/archive/refs/heads/main.zip), extract it, and open `docs/repair-library/index.html` in your browser. The index groups documents by symptom and links directly to the relevant service manual pages. To verify the collection, run `shasum -a 256 -c SHA256SUMS` from `docs/repair-library/`.

## Install on macOS

The build has been tested on Apple silicon. The pinned OpenCV wheel for Apple silicon requires macOS 15 or later. Install the Xcode Command Line Tools and Homebrew, then run these commands from Terminal.

```sh
git clone https://github.com/kekefreedog/CrazyDimageScanElite5400.git
cd CrazyDimageScanElite5400
brew install python@3.11 pkgconf libusb ffmpeg exiftool libtiff little-cms2 jpeg-turbo
PIP_INDEX_URL=https://pypi.org/simple ./setup.sh
```

Setup builds the patched SANE Avision backend and the JPEG contact-sheet renderer and prepares the OpenCV environment for dust cleaning and color correction. To use a local SANE 1.4.0 source archive, pass its path to `setup.sh`. The build verifies its SHA-256 digest.

Copy the following files from your original DiMAGE Scan Utility installation or installer. The filenames are case-sensitive on some volumes.

| File from Minolta | Destination under the project | Purpose |
| --- | --- | --- |
| `DS_Elite5400.BIN` | `Scanner Files/Driver/` | Operating firmware for an FS-V4 requesting it at startup. The launcher checks its SHA-256 before use. |
| `MLTF5400.icc` and `MLTF5400p.icc` | `Scanner Files/Official Minolta/Profiles/` | Minolta input profiles used by Auto tone for 8-bit and linear 16-bit RGB. |
| Category folders containing `*.135` files | `Scanner Files/Official Minolta/Jobs/` | Optional original factory output layouts. Preserve the category subfolders. |

Open the launcher from Finder or run it from Terminal. To try the animation or inspect the options without touching a scanner:

```sh
./CrazyDimageScanElite5400.command --demo
./CrazyDimageScanElite5400.command --help
```

## Scan a holder

1. Connect the scanner over USB and close other scanning applications. Open `CrazyDimageScanElite5400.command` and follow the initialization and holder prompts.
2. Select the occupied slots and a preset. Preview is 675 dpi, Everyday and Dust are 2700 dpi, and Archive is 5400 dpi. Production presets normally save 16-bit RGB TIFFs.
3. With **Preview first** enabled, review the frames, adjust rotation or brightness, and confirm the selection. **Dust** uses a separate infrared capture to clean the RGB image.
4. After ejection, choose **C** to load another holder into the same batch and continue frame numbering. Choose **N** to generate a labeled JPEG contact sheet and begin a new batch, or **Q** to exit. If a batch is interrupted, the launcher offers to resume it.

A very dark preview triggers one more 675 dpi capture. The launcher requests +2 EV of RGB exposure and uses a 16-bit read when the Minolta profiles are installed. If autofocus found too little detail, it can retry at the longer exposure. If the scanner still returns a flat dark frame, the batch stops and can be resumed after checking the slide and calibrating with the holder out.

Autofocus starts at zero and measures a small patch at the center of the film. The launcher and driver limit lens targets to **−32 through +32** in FS-V4 focus units. A flat patch ends that focus attempt at zero. A dark-slide retry can increase exposure while keeping the same travel limit. A saved focus within the limit can be reused for the final scan. These numbers are a conservative software limit. Minolta’s service manual describes the movement without specifying numeric motor stops.

Review shows a **Proposed** exposure for each slot and selects it for the production scan. For example, **Proposed +2.0 EV (autofocus)** means the scanner found focus at four times its normal RGB exposure. When there is no recorded autofocus exposure, the proposal uses the exposure of the saved preview. Use **+** or **−** to adjust the selected frame by half a stop, **A** to restore its proposal, or **0** for normal exposure. Review updates the JPEG and remembers your choice if you resume the batch.

## Where images go

```text
scanned/
└── 20261204_17h43m25s_dust/
    ├── 20261204_17h43m25s_dust_frame01.tiff
    ├── 20261204_17h45m02s_dust_frame02.tiff
    └── contactsheet.jpg
```

Each production folder is named for its first capture. TIFFs use lossless ZIP compression. A typical two-column contact sheet is 4800 pixels wide at 600 ppi. Previews and interrupted-session checkpoints use separate local folders. On upgrade, the launcher moves recognized top-level production batches under `scanned/` after it acquires the session lock. If a destination with the same name already exists, both folders are kept.

## License

The application, contact-sheet renderer and project-authored documentation are available under the [MIT License](LICENSE). The modified SANE Avision backend and its patches use the upstream GPL-2.0-or-later terms with the SANE linking exception. See the [SANE licensing notes](Scanner%20Files/Driver/LICENSE) and [GPL text](Scanner%20Files/Driver/COPYING). Minolta retains the rights to its firmware, profiles and manuals.

Third-party publications, photographs and charts in the repair library retain their original copyrights. The library links to their sources.
