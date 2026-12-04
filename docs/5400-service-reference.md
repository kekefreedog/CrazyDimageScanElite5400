# DiMAGE Scan Elite 5400 technical and repair reference

Use this guide for the **original Minolta DiMAGE Scan Elite 5400**, service model **2890-100** and device inquiry name **FS-V4**. On USB it identifies as **0686:400e**. The later 5400 II is service model **2892-100** and has a different service manual and driver. Check the label and USB ID before selecting firmware or ordering parts. [Original service manual](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=1) · [SANE device list](https://www.sane-project.org/sane-mfgs.html#Z-MINOLTA) · [5400 II identification](https://www.manualslib.com/manual/2297790/Konica-Minolta-Dimage-Scan-Elite-5400-Ii.html)

## Manual shelf

| Reference | Where to look |
| --- | --- |
| [Minolta hardware manual, English, 9222-2890-11](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html) | Printed pp. 7–9 show the controls, connections and startup. Pages 10–12 illustrate the holders, insertion mark and ejection. Page 16 covers the manual focus dial, pp. 20–22 cover troubleshooting and the door, and p. 23 lists specifications. |
| [DiMAGE Scan Utility software manual, English](https://www.konicaminoltasupport.com/fileadmin/scanner_minolta/manuals/software/os7310_110e.pdf) | Printed pp. 18–20 cover prescan and final scan, p. 24 covers Digital ICE, pp. 30–39 cover preferences, exposure and focus, p. 43 covers Jobs, p. 62 covers batch operation, and pp. 66–69 cover color matching. There is also a [readable mirror](https://manuzoid.com/manuals/wwYBa-Minolta%20DIMAGE%20SCAN%20ELITE%205400%20Software%20Manual). |
| [Minolta 2890 service manual, illustrated PDF](https://archive.org/download/manualzilla-id-7367970/7367970.pdf) | Use the **PDF viewer page numbers** below. Section numbering in the printed manual restarts. An [alternate copy](https://manualzilla.com/doc/7367970/minolta-dimage-scan-elite-5400-service-manual) is available. |
| [SANE Avision source, version 1.4.0](https://gitlab.com/sane-project/backends/-/blob/1.4.0/backend/avision.c) | Baseline for USB transport and status handling. The [project driver directory](../Scanner%20Files/Driver/) contains the matching changes, build recipe and license notices. |

### Finding a repair in the 34-page service PDF

| PDF pages | Use |
| --- | --- |
| [1–3](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=1) | Identify the model and look up the capture area, optics and original test conditions. |
| [4–9](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=4) | Match a component in the exploded drawing to the adjacent parts list. Pages 6–7 cover the housing, dial and arm. Pages 8–9 cover the scan unit and boards. |
| [10–14](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=10) | Check the parts modification notices for revisions, substitutions and parts sold together before buying a donor component. |
| [15–22](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=15) | Technician’s repair guide. Page 18 covers the fluorescent lamp, pp. 19–20 show cable routing and connectors, p. 21 covers focus-dial alignment and p. 22 lists tools and jigs. |
| [23–34](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=23) | Post-repair checks. Page 25 lists operating checks. Pages 26–34 specify the test charts, measurements and acceptance criteria for image performance. |

For a parts search, the service list gives `2890-0401-01` for the main PCB assembly and `2890-0091-01` for the focus motor. A focus error alone does not establish that the motor has failed. Use the parts notices and the service checks to narrow the diagnosis. Internal lamp and board work involves high voltage. Minolta directs owners to qualified service personnel. [Parts list, PDF p. 9](https://archive.org/download/manualzilla-id-7367970/7367970.pdf#page=9) · [Hardware safety instructions, p. 2](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html?page=2)

## Checks you can do with the case closed

| Symptom | First check | What the result tells you |
| --- | --- | --- |
| Scanner missing in the launcher | In macOS **System Information → USB**, look for vendor `0x0686` and product `0x400e`. Try a known-good data cable directly on the Mac or its USB adapter. | A missing entry points to power or the USB connection. If the ID is present, close other scanner apps and check the local driver build. |
| Startup requests firmware | Start with the holder out and the mechanism quiet. Check the local firmware checksum below. | This driver recognizes the FS-V4 request from revision 1.07 and verifies the 1.10 image before loading it. An unexpected revision or checksum needs investigation. |
| Holder is at the door, but the app still says empty | Use the FH-M10 for up to six 35 mm frames or the SH-M10 for up to four mounted slides. After initialization, guide the holder level to its insertion mark and let go when the scanner takes it. | A holder resting at the ejected position can look loaded. Let motion stop before confirming the prompt. See the [holder drawings, pp. 10–12](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html?page=10). |
| Ejection times out or the driver reports a feeder jam | Record the slot, last completed stage, indicator state and whether the holder moved. If the unit is quiet and idle, use its front eject button once and wait for it to present the holder. | The error reports a transport failure. Repeated grinding or hard clicking is a reason to switch off and leave the holder in place. Avoid pulling it or retrying scans. The reset-tool directions on hardware p. 22 concern the **door**. [Loading and ejection](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html?page=12) · [Door instructions](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html?page=22) |
| One frame is soft | Inspect the center and corners at full resolution, then compare with a flat, detailed slide in the same slot. Check the terminal for a measured focus position or the low-detail message. | A featureless center can prevent a confident focus reading. A repeatable focus problem across several flat slides merits the dial and optical checks on service pp. 21 and 26–34. |
| Image is dark or the Dust result looks wrong | Compare the same slide with the same brightness, Auto tone and rotation. Use Everyday and Dust at 2700 dpi to isolate the infrared step. For a color comparison, use an ordinary color slide with recognizable neutral areas. | The visible capture, infrared correction, exposure and ICC conversion occur at different stages. A difference confined to the Dust rendering is a useful diagnostic before investigating the lamp. |

## Read-only checks on macOS

Run these from the project directory. The first command reads the USB registry. The remaining commands inspect local files. They can all run while a batch is open.

```sh
ioreg -p IOUSB -l -w 0 | grep -Ei 'minolta|FS-V4|5400'
shasum -a 256 'Scanner Files/Driver/DS_Elite5400.BIN'
file 'Scanner Files/Driver/libsane-minolta5400.so'
otool -L 'Scanner Files/Driver/libsane-minolta5400.so'
```

The expected firmware SHA-256 is `cbb19541b71846fb0504ad18ab449808f72af1eb1c7291bd9010a422071d23fe` for the 57,165-byte image. A checksum mismatch is a reason to check the model and installation media. The device registry can use a generic product name, so verify the numeric IDs in System Information if the text search is empty. [Firmware and USB checks in the launcher](../Scanner%20Files/minolta_sane.py)

## How this driver works

- **Startup.** The driver reads the model, firmware request and holder state. With an empty scanner it can obtain dark-reference data and apply shading correction. A loaded holder follows a separate ready-state check, so a resumed scan can keep its position when the device confirms readiness. [Startup implementation](../Scanner%20Files/Driver/minolta_startup.c) · [Session opening](../Scanner%20Files/minolta_sane.py)
- **Focus.** For each selected frame, the FS-V4 performs a center-line lens sweep. The driver scores neighboring samples for contrast and applies a position when it finds a sufficiently distinct peak. Production can reapply a measured preview position for the same slot. A holder reload starts a fresh focus record. [Focus measurement](../Scanner%20Files/Driver/minolta_focus.c) · [Frame and session handling](../Scanner%20Files/scan_presets.py)
- **Transport.** The driver checks holder type and frame position after a move. Its ejection command waits for release confirmation. A timeout means release could not be verified. Capture, parking and ejection are separate stages, so a saved frame can survive a later transport failure. [Transport changes](../Scanner%20Files/Driver/5400-transport.patch) · [Frame-ready checks](../Scanner%20Files/Driver/5400-frame-ready.patch)
- **Image path.** At maximum optical resolution the original 5400 covers up to 5232 × 7800 samples. The Dust preset identifies the RGB and infrared captures, uses infrared information to locate defects, and repairs the RGB image. Auto tone handles the ICC conversion separately. The production writer then compresses the TIFF losslessly. [Hardware specifications, p. 23](https://www.manualslib.com/manual/368055/Minolta-Dimage-Scan-Elite-5400.html?page=23) · [Dust processing](../Scanner%20Files/dust_clean.py) · [Color processing](../Scanner%20Files/scan_color.py)

When reporting a fault, include the macOS version, Mac architecture, USB ID, displayed firmware revision, holder type, slot, preset and last terminal error. Mention the indicator state, sound, and whether the same symptom followed the film or stayed with one slot. Session checkpoints can contain personal captions, dates and paths. A short error excerpt is usually sufficient.

## Offline reference library

The original hardware manual, software manual and service manual can be kept under `Scanner Files/Official Minolta/` for offline reading. Use the **Service manual 2890.pdf** filename to distinguish it from the 5400 II manual. The DiMAGE installation media also provide the help index, factory Jobs and input profiles. Copies from the media are stored locally under their original terms. The public links above work independently of the local library.
