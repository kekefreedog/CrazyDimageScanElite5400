#!/usr/bin/env python3
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import threading
from collections import Counter
from contextlib import contextmanager, nullcontext
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

from minolta_sane import HolderBusy, HolderNotReady, ROTATION_FILTERS, allowed_focus, open_scanner, scanner_on_usb
from scan_session import (BatchSession, OPTIONS, choose_session, launcher_lock, organize_batches,
                          production_frames, results_directory)
from scan_terminal import action_prompt, connection_view, interactive_output, stage_heading, stage_note, styled


SUPPORT = Path(__file__).resolve().parent
ROOT = SUPPORT.parent
JOB_DIR = SUPPORT / "Official Minolta" / "Jobs"
PRESETS = {
    "preview": ("Preview", 675, "Color"),
    "everyday": ("Everyday", 2700, "16bit Color"),
    "archive": ("Archive", 5400, "16bit Color"),
    "dust": ("Color film with infrared dust cleaning", 2700, "16bit Color"),
}


def tool(name):
    executable = shutil.which(name) or Path("/opt/homebrew/bin") / name
    if name == "exiftool" and not Path(executable).is_file():
        executable = Path("/Applications/Shutter Encoder.app/Contents/app/Library/exiftool")
    if not Path(executable).is_file():
        if name == "exiftool":
            raise ValueError("Adding photo details requires ExifTool. Install it with brew install exiftool.")
        raise ValueError(f"{name} is missing. Install it before using this preset.")
    return str(executable)


def holder_slots(value):
    slots = []
    for part in value.split(","):
        match = re.fullmatch(r"([1-6])(?:\s*-\s*([1-6]))?", part.strip())
        if not match:
            raise ValueError("Use occupied slots 1 to 6, for example 1-3,5. Slides use slots 1 to 4.")
        first = int(match[1])
        last = int(match[2] or first)
        if last < first:
            raise ValueError("Enter slot ranges in ascending order, for example 2-4.")
        for slot in range(first, last + 1):
            if slot not in slots:
                slots.append(slot)
    return slots


def check_date(taken):
    if not taken:
        return
    if not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?", taken):
        raise ValueError("Use YYYY, YYYY-MM or YYYY-MM-DD for the original photo date.")
    parts = [int(part) for part in taken.split("-")]
    try:
        date(*(parts + [1] * (3 - len(parts))))
    except ValueError as error:
        raise ValueError(f"Invalid original photo date {taken}.") from error


def metadata_command(taken, caption):
    tags = []
    if taken:
        check_date(taken)
        tags.append(f"-XMP-photoshop:DateCreated={taken}")
    if caption:
        tags.append(f"-XMP-dc:Description={caption}")
    if tags:
        return [tool("exiftool"), "-q", "-P", "-overwrite_original", *tags]
    return []


def tag_saved(command, *images):
    if command:
        try:
            subprocess.run([*command, *images], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            paths = ", ".join(str(image) for image in images)
            raise ValueError(f"Could not finish writing photo details. Check the saved TIFFs at {paths}") from error


def choose_item(title, items, default):
    print(f"\n{title}")
    for number, item in enumerate(items, 1):
        print(f"  {number}. {item}")
    choice = input(f"Number [{items.index(default) + 1}], or q to quit: ").strip().lower()
    if choice == "q":
        raise SystemExit(0)
    if not choice:
        return default
    if not choice.isdecimal() or not 1 <= int(choice) <= len(items):
        raise ValueError("Choose one of the listed numbers.")
    return items[int(choice) - 1]


def factory_paths():
    return {p.relative_to(JOB_DIR).with_suffix("").as_posix(): p for p in JOB_DIR.glob("*/*.135")}


def factory_job(job_id, bits, interactive, paths=None):
    if paths is None:
        paths = factory_paths()
    if "Default/Default" not in paths:
        raise ValueError(f"The factory Job files are missing from {JOB_DIR}.")
    if interactive:
        categories = sorted({p.parent.name for p in paths.values()})
        category = choose_item("Job category", categories, "Default")
        jobs = sorted(p.stem for p in paths.values() if p.parent.name == category)
        job_id = category + "/" + choose_item("Factory Job", jobs, jobs[0])
    job_id = job_id or "Default/Default"
    if job_id not in paths:
        raise ValueError(f"Unknown factory Job: {job_id}. See {JOB_DIR.parent / 'Settings.html'}.")
    easy = paths[job_id].parent.name == "EasyScan"
    if interactive and not easy:
        bits = int(choose_item("Bits per RGB channel", ["8", "16"], "8"))
    if easy and bits == 16:
        raise ValueError("Minolta Easy Scan specifies 8 bits per channel.")
    # Job names use several legacy encodings. The ScanSetting block itself is ASCII.
    raw = paths[job_id].read_bytes()
    begin = raw.index(b"<ScanSetting>")
    end = raw.index(b"</ScanSetting>", begin) + len(b"</ScanSetting>")
    fields = {e.tag: e.text for e in ET.fromstring(raw[begin:end])}
    return job_id, fields, bits or 8


def render_factory_job(source, target, job, bits, rotation=0):
    # The factory's full prescan grid is 654 pixels across by 975 along the film.
    # Minolta stores the trimming width along the film and GUI offsets in scanner axes.
    crop = (f"crop=w=round(iw*{int(job['trimmingSizeH'])}/654)"
            f":h=round(ih*{int(job['trimmingSizeW'])}/975)"
            f":x=round(iw*{int(job['GUIxOffset'])}/654)"
            f":y=round(ih*{int(job['GUIyOffset'])}/975):exact=1")
    width, height = int(job["xLength"]), int(job["yLength"])
    subprocess.run([tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror", "-i", str(source),
                    "-vf", f"{crop},scale={width}:{height}:flags=lanczos,setsar=1,{ROTATION_FILTERS[rotation]}",
                    "-frames:v", "1", "-pix_fmt", "rgb24" if bits == 8 else "rgb48le",
                    "-dpi", job["outputRes"], "-compression_algo", "raw", "-update", "1",
                    str(target)], check=True)


def infrared_signature(path):
    # FS-V4 returns IR in the red channel, with only rounding noise in green/blue.
    # Inspect 16-bit samples so a dim color photograph isn't mistaken for infrared.
    import array
    raw = subprocess.check_output([tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path),
                                   "-vf", "scale=96:96:flags=area", "-pix_fmt", "rgb48le",
                                   "-frames:v", "1", "-f", "rawvideo", "-"])
    samples = array.array("H", raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if len(samples) != 96 * 96 * 3:
        raise ValueError(f"Incomplete channel sample from {path}.")
    red, green, blue = samples[::3], samples[1::3], samples[2::3]
    if max(red) <= 128:
        return False
    if max(green) <= 16 and max(blue) <= 16:
        return True
    # Some FS-V4 calibrations leave a small, nearly identical signal in G and B.
    # Restrict the comparison to illuminated samples, above the black pedestal.
    bright = sorted(red)[len(red) * 95 // 100]
    signal = [(r, g, b) for r, g, b in zip(red, green, blue) if r >= max(1024, bright // 4)]
    if len(signal) < len(red) // 20:
        return False
    faint = sum(max(g, b) <= 0.16 * r and abs(g - b) <= 0.02 * r for r, g, b in signal)
    return faint >= 0.98 * len(signal)


def identify_captures(first, second):
    ir_first, ir_second = infrared_signature(first), infrared_signature(second)
    if ir_first == ir_second:
        raise ValueError(f"Could not identify a unique red-channel infrared image. Both captures are in {first.parent}.")
    return (second, first) if ir_first else (first, second)


def scan_name(start, preset, frame, factory=None):
    if factory:
        job = re.sub(r"[^a-z0-9]+", "_", factory[0].lower()).strip("_")
        preset = f"factory_{job}"
    return f"{start:%Y%m%d_%Hh%Mm%Ss}_{preset}_frame{frame:02d}"


def new_scan_path(stem, source=None, parent=None):
    # mkdir and link both reserve the name atomically, including concurrent rescans.
    parent = ROOT if parent is None else parent
    index = 1
    while True:
        name = stem if index == 1 else f"{stem}_{index:02d}"
        path = parent / (name + ".tiff" if source is not None else name)
        try:
            if source is None:
                path.mkdir()
            else:
                os.link(source, path)
            return path
        except FileExistsError:
            index += 1


def compress_tiff(source, target):
    # libtiff preserves sample values and bit depth. Restore metadata directories and
    # the original XMP packet, which tiffcp can omit when it rebuilds the strips.
    subprocess.run([tool("tiffcp"), "-c", "zip:2:p6", "-r", "32", source, target], check=True)
    subprocess.run([tool("exiftool"), "-q", "-overwrite_original", "-TagsFromFile", source,
                    "-all:all", "-XMP", target], check=True)


def publish_frame(state, slot, source):
    if not state.data.get("batch"):
        first = min(state.data["outputs"].values())
        destination = results_directory(state.root)
        destination.mkdir(exist_ok=True)
        batch = new_scan_path(first.rsplit("_frame", 1)[0], parent=destination)
        state.update(batch=batch.name, batch_parent="scanned")
    target = state.published_image(slot)
    if source != target:
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".saving-") as directory:
            encoded = Path(directory) / "frame.tiff"
            compress_tiff(source, encoded)
            os.link(encoded, target)
    return target


def finish_dust_scan(folder, name, metadata, dpi, keep_ir=False, *, auto_tone=False, ev=0.0, optical=False):
    first, second = folder / "Pass-1.tiff", folder / "Pass-2.tiff"
    visible, infrared = identify_captures(first, second)
    with tempfile.TemporaryDirectory(prefix=".dust-", dir=folder) as directory:
        encoded = Path(directory) / (name + ".tiff")
        subprocess.run([SUPPORT / "Software" / "dust-env" / "bin" / "python", SUPPORT / "dust_clean.py",
                        visible, infrared, encoded, str(dpi)], check=True)
        # An explicit recovery can archive both exposures. Normal production keeps one TIFF.
        if keep_ir:
            sources = folder / "Sources"
            sources.mkdir(exist_ok=True)
            for raw, backup in ((visible, sources / "Original.tiff"), (infrared, sources / "Infrared.tiff")):
                if not backup.exists() or not backup.samefile(raw):
                    os.link(raw, backup)
        if auto_tone or (ev and not optical):
            target = write_soft_tiff(encoded, metadata, dpi, 16, output_dir=folder,
                                     ev=ev, auto=auto_tone, optical=optical)
        else:
            tag_saved(metadata, encoded)
            target = new_scan_path(name, encoded, folder)
        first.unlink()
        second.unlink()
    return target


@contextmanager
def finish_dust_batch(scans, metadata, dpi, auto_tone, state=None):
    try:
        yield
    finally:
        # Process the saved exposures after releasing the hardware. A transport
        # fault or an incomplete pair still leaves every acquired frame on disk.
        previous_error = sys.exc_info()[0]
        errors = []
        for slot, folder in scans.items():
            if not (folder / "Pass-2.tiff").is_file():
                continue
            try:
                scans[slot] = finish_dust_scan(folder, folder.name, metadata, dpi, auto_tone=auto_tone,
                                               ev=state.render_ev(slot) if state else 0.0,
                                               optical=state.optical_exposure(slot) if state else False)
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                errors.append(f"Slot {slot} in {folder}: {error}")
        if errors:
            message = "\n".join(errors)
            if previous_error is None:
                raise ValueError(message)
            print(message, file=sys.stderr)


@contextmanager
def film_animation(slot, cached=False):
    """Keep the scanner on the caller's thread and draw only on an interactive terminal."""
    stream = sys.stderr
    if not interactive_output(stream) or not sys.stdout.isatty():
        yield None
        return

    stopped = threading.Event()
    label = f"Slot {slot}"
    state = ("Cached image" if cached else "Waiting for data", 0, 0)
    faces = ("(o_o)", "(o_o)", "(o_-)", "(^_^)")

    def update(phase, received, expected):
        nonlocal state
        state = (phase, received, expected)

    def draw():
        tick = 0
        while not stopped.is_set():
            width = max(0, shutil.get_terminal_size((80, 24)).columns - 1)
            phase, received, expected = state
            prefix = f"  {label}  │  {phase}  "
            if expected > 0:
                ratio = max(0, min(1, received / expected))
                size = max(1, min(24, width - len(prefix) - 13))
                bars = round(size * ratio)
                detail = f"{'━' * bars}{'─' * (size - bars)} {int(100 * ratio):3d}%"
            else:
                detail = f"{received / 1048576:.1f} MiB" if received else "·" * (1 + tick % 3)
            face = "  " + faces[tick % len(faces)]
            rest = max(0, width - len(prefix))
            line = (styled(prefix[:width], "1", stream) + styled(detail[:rest], "1;36", stream)
                    + styled(face[:max(0, rest - len(detail))], "2;36", stream))
            stream.write("\r\x1b[2K" + line)
            stream.flush()
            tick += 1
            stopped.wait(0.25)

    animator = threading.Thread(target=draw, name="film-animation", daemon=True)
    animator.start()
    try:
        yield update
    finally:
        stopped.set()
        animator.join()
        stream.write("\r\x1b[2K")
        stream.flush()


def confirmed(action):
    while True:
        answer = input(action_prompt(action, "cancel")).strip().lower()
        if not answer:
            return True
        if answer in ("q", "exit"):
            print("Scan cancelled.")
            return False


def welcome_scanner():
    stage_heading("Scanner setup", welcome=True)
    connected = scanner_on_usb()
    illustrate = True
    while True:
        connection_view(connected, illustrate=illustrate)
        illustrate = False
        while True:
            answer = input(action_prompt("initialize" if connected else "recheck USB", "exit")).strip().lower()
            if answer in ("exit", "q"):
                print("Scan cancelled.")
                return False
            if answer in ("", "ok"):
                break
        # Also catches a scanner unplugged while the user was reading the prompt.
        connected = scanner_on_usb()
        if connected:
            return True


@contextmanager
def initialized_scanner():
    stage_note("Initializing…", status=True)
    with open_scanner() as scanner:
        yield scanner


def load_holder(scanner, slots, prompt):
    numbers = ", ".join(map(str, slots))
    slot_label = ("Slot " if len(slots) == 1 else "Slots ") + numbers
    if scanner.loaded_at_open:
        stage_note(f"{slot_label} · Holder loaded.", status=True)
    else:
        stage_note(f"{slot_label} · Slide the holder level to the mark, arrow facing up and pointing in.", status=True)
    deadline = time.monotonic() + 120
    action = "continue when the light is steady"
    while True:
        if prompt and not confirmed(action):
            return False
        try:
            capacity = scanner.holder_capacity()
        except HolderNotReady as error:
            # Only poll the sensor. Keep the initialized session open through a manual recheck.
            if not prompt:
                if isinstance(error, HolderBusy) and time.monotonic() < deadline:
                    time.sleep(1)
                    continue
                raise ValueError(f"{error} Run with --prompt-holder to recheck interactively.") from error
            stage_note(f"{error} If you hear repeated grinding, switch the scanner off and type Q.", status=True)
            action = "recheck when quiet and steady"
            continue
        if capacity > 1:
            break
        if prompt:
            stage_note("No holder detected yet.", status=True)
            action = "recheck when the light is steady"
        elif time.monotonic() >= deadline:
            raise ValueError("No holder detected within two minutes. Use --prompt-holder for manual confirmation.")
        else:
            time.sleep(1)
    if max(slots) > capacity:
        raise ValueError(f"The loaded holder has {capacity} slots. Your selection includes slot {max(slots)}.")
    return True


def print_paths(label, images):
    if not images:
        return
    print(f"\n{label}", flush=True)
    for slot, path in images.items():
        paths = sorted(path.glob("*.tiff")) if path.is_dir() else [path]
        for image in paths:
            print(f"  Slot {slot}  {image}", flush=True)
            if "preview" in label.lower() and preview_jpeg_path(image).is_file():
                print(f"          JPEG  {preview_jpeg_path(image)}", flush=True)


def preview_jpeg_path(path):
    if path.parent == ROOT:
        return ROOT / "Previews" / path.with_suffix(".jpg").name
    return path.with_suffix(".jpg")


def render_auto_tone(source, target, bits, dpi, ev=0.0, auto=True, optical=False):
    python = SUPPORT / "Software" / "dust-env" / "bin" / "python"
    args = [python, SUPPORT / "scan_color.py", source.resolve(), target.resolve(), str(bits), str(dpi), str(ev)]
    if not auto:
        args.append("--manual")
    if optical:
        args.append("--optical")
    subprocess.run(args, check=True)


def preview_levels(tiff, ffmpeg, *, report_shadows=False):
    """Meter the film interior, excluding the mount and isolated dust specks."""
    sample = subprocess.check_output([ffmpeg, "-nostdin", "-v", "error", "-i", str(tiff),
                                      "-vf", "crop=iw*0.9:ih*0.9,scale=160:160:flags=neighbor",
                                      "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
    if len(sample) != 160 * 160 * 3:
        raise ValueError(f"Incomplete preview sample from {tiff}.")
    channels = [sample[i::3] for i in range(3)]
    levels = sorted(map(max, zip(*channels)))
    high = levels[99 * len(levels) // 100]
    if report_shadows and high > DARK_PREVIEW_WHITE:
        dark = Counter(rgb for rgb in zip(*channels) if max(rgb) <= 16)
        if dark:
            rgb, count = dark.most_common(1)[0]
            share = count / len(levels)
            if share >= .10:
                print(f"Shadow check: {share:.0%} of the sampled picture has one dark RGB value {rgb}. "
                      "A tone curve cannot recover detail in those pixels.", flush=True)
    # Preserve a mostly black image with a small highlight or a colored edge.
    detail = any(max(channel) - min(channel) > 1 for channel in channels)
    return levels[len(levels) // 100], high, detail


# The 8-bit FS-V4 previews from an unlit frame can sit at code 10 throughout.
DARK_PREVIEW_WHITE = 24
DARK_PREVIEW_EV = 2.0


def write_preview_jpeg(tiff, target, ffmpeg, metadata, soft=False, ev=0.0, *, strict=False):
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".jpeg-") as directory:
        stage = Path(directory).resolve()
        encoded = stage / "preview.jpg"
        source = tiff
        if soft or ev:
            adjusted = stage / "auto-tone.tiff"
            try:
                render_auto_tone(tiff, adjusted, 8, PRESETS["preview"][1], ev, auto=soft)
            except (OSError, subprocess.CalledProcessError) as error:
                if ev or strict:
                    raise
                print(f"Auto tone unavailable. Showing the original capture in this preview. {error}", file=sys.stderr)
            else:
                source = adjusted
        subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(source.resolve()),
                        "-frames:v", "1", "-c:v", "mjpeg", "-pix_fmt", "yuvj444p", "-q:v", "2",
                        "-update", "1", str(encoded)], cwd=stage, check=True)
        if source != tiff:
            tag_saved([tool("exiftool"), "-q", "-overwrite_original", "-TagsFromFile", str(source),
                       "-ICC_Profile"], encoded)
        tag_saved(metadata, encoded)
        encoded.replace(target)


def write_soft_tiff(path, metadata, dpi, bits, *, output_dir=None, ev=0.0, auto=True, optical=False):
    parent = output_dir or path.parent
    if path.is_dir():
        source = path / "Cleaned.tiff"
        if not source.is_file():
            source = path / "Original.tiff"
        parent, stem = path, "Soft"
    else:
        source, stem = path, path.stem + "_autotone"
    with tempfile.TemporaryDirectory(dir=parent, prefix=".soft-") as directory:
        stage = Path(directory).resolve()
        encoded = stage / "soft.tiff"
        render_auto_tone(source, encoded, bits, dpi, ev, auto, optical)
        tag_saved(metadata, encoded)
        return new_scan_path(stem, encoded, parent)


@contextmanager
def saved_files():
    previews, scans = {}, {}
    try:
        yield previews, scans
    finally:
        print_paths("Saved preview files", previews)
        print_paths("Saved production files", scans)


def review_selection(previews, ffmpeg, production, rotations, metadata, soft=False, state=None):
    print_paths("Previews ready to review", previews)
    proposals = {slot: state.exposure_proposal(slot) if state else (0.0, "preview") for slot in previews}
    stops = {slot: state.brightness(slot) if state else 0.0 for slot in previews}

    def adjust(slot, delta):
        if delta is None:
            ev = proposals[slot][0]
        elif delta == 0:
            ev = 0.0
        else:
            ev = min(3.0, max(-2.0, stops[slot] + delta))
        if ev == stops[slot]:
            return
        path = previews[slot]
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".brightness-") as directory:
            jpeg = Path(directory) / "preview.jpg"
            base = state.preview_exposure(slot) if state else 0.0
            write_preview_jpeg(path, jpeg, ffmpeg, metadata, soft, ev - base, strict=True)
            if state:
                prior = state.data.get("brightness", {})
                try:
                    state.update(brightness={**prior, str(slot): ev})
                    jpeg.replace(preview_jpeg_path(path))
                except OSError:
                    state.update(brightness=prior)
                    raise
            else:
                jpeg.replace(preview_jpeg_path(path))
        stops[slot] = ev

    def turn(slot, degrees):
        path = previews[slot]
        # Replace the TIFF only after the lossless pixel turn and tagging both succeed.
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".rotate-") as directory:
            rotated = Path(directory) / "rotated.tiff"
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                            "-vf", ROTATION_FILTERS[degrees % 360], "-frames:v", "1", "-pix_fmt", "rgb24",
                            "-dpi", str(PRESETS["preview"][1]), "-compression_algo", "deflate", "-update", "1",
                            str(rotated)], check=True)
            tag_saved(metadata, rotated)
            jpeg = rotated.with_suffix(".jpg")
            base = state.preview_exposure(slot) if state else 0.0
            write_preview_jpeg(rotated, jpeg, ffmpeg, metadata, soft, stops[slot] - base)
            prior = Path(directory) / "prior.tiff"
            os.link(path, prior)
            if state:
                state.update(turn=dict(slot=slot, inode=path.stat().st_ino, angle=(rotations[slot] + degrees) % 360))
            rotated.replace(path)
            try:
                jpeg.replace(preview_jpeg_path(path))
            except OSError:
                prior.replace(path)
                raise
        rotations[slot] = (rotations[slot] + degrees) % 360
        if state:
            state.data["rotations"][str(slot)] = rotations[slot]
            state.update(turn=None)

    if sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get("TERM", "dumb") not in ("", "dumb"):
        import curses
        from scan_terminal import review_frames

        try:
            curses.setupterm()
        except curses.error:
            pass
        else:
            return curses.wrapper(review_frames, previews, ffmpeg, production, rotations, turn, stops, proposals, adjust)

    for slot, (ev, source) in proposals.items():
        print(f"Slot {slot} · Scan {stops[slot]:+.1f} EV · Proposed {ev:+.1f} EV ({source})")
    print("To rotate a preview 90 degrees, enter L or R and its slot (for example R 2).")
    print("For slot 2, + 2 or - 2 adjusts half a stop, A 2 uses the proposal, and 0 2 sets zero EV.")
    while True:
        choice = input("Return for all, enter slots, adjust a frame, or q to eject: ").strip()
        brightness = re.fullmatch(r"([+\-0a])\s*([1-6])", choice, re.IGNORECASE)
        if brightness:
            slot = int(brightness[2])
            if slot not in previews:
                print("Choose a previewed slot.")
                continue
            try:
                adjust(slot, {"+": 0.5, "-": -0.5, "0": 0.0, "a": None}[brightness[1].lower()])
                print(f"Slot {slot} brightness {stops[slot]:+.1f} EV  {preview_jpeg_path(previews[slot])}")
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                print(f"Could not update brightness. {error}", file=sys.stderr)
            continue
        match = re.fullmatch(r"([lr])\s*([1-6])", choice, re.IGNORECASE)
        if match:
            slot = int(match[2])
            if slot not in previews:
                print("Choose a previewed slot.")
                continue
            try:
                turn(slot, 90 if match[1].lower() == "r" else -90)
            except (OSError, ValueError, subprocess.CalledProcessError) as error:
                print(f"Rotation failed. Previous preview kept. {error}", file=sys.stderr)
                continue
            print(f"Slot {slot} now {rotations[slot]}° clockwise  {previews[slot]}")
            continue
        if choice.lower() == "q":
            return []
        try:
            selected = holder_slots(choice) if choice else list(previews)
            if any(slot not in previews for slot in selected):
                raise ValueError("Choose only slots shown in the preview list.")
        except ValueError as error:
            print(error)
            continue
        ordered = [slot for slot in previews if slot in selected]
        numbers = ", ".join(map(str, ordered))
        answer = input(f"Scan slots {numbers} with {production}? Type yes to start, or Return to reselect: ")
        if answer.strip().lower() == "yes":
            return ordered


def save_preview(scanner, ffmpeg, frame, dpi, rotation, metadata, soft, preview_dir, saved, state, retry_focus):
    key = "previews" if preview_dir else "outputs"
    prior = state.artifact(key, frame) if state else None
    parent = preview_dir or (state.capture_parent if state else ROOT)
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".preview-") as directory:
        stage = Path(directory)
        image = stage / "normal.tiff"
        if prior and prior.is_file():
            image = prior
        else:
            with film_animation(frame) as progress:
                scanner.capture(image, dpi, ffmpeg, rotation, progress)
        low, high, detail = preview_levels(image, ffmpeg, report_shadows=True)
        exposure = 0.0
        if high <= DARK_PREVIEW_WHITE:
            longer = scanner.set_option("exposure", round(100 * 2 ** DARK_PREVIEW_EV), optional=True)
            profiles = SUPPORT / "Official Minolta" / "Profiles"
            linear, display = profiles / "MLTF5400p.icc", profiles / "MLTF5400.icc"
            deep = linear.is_file() and display.is_file()
            if longer or deep:
                depth = "16-bit" if deep else "8-bit"
                setting = f"+{DARK_PREVIEW_EV:g} EV" if longer else "normal exposure"
                stage_note(f"Dark preview in slot {frame}. Trying one {depth} capture at {setting}.")
                if deep:
                    scanner.set_option("mode", "16bit Color")
                if longer and retry_focus:
                    retry_focus(DARK_PREVIEW_EV)
                if state:
                    state.update(stage=f"Preview · slot {frame} · dark-slide retry")
                brighter = stage / "longer.tiff"
                with film_animation(frame) as progress:
                    scanner.capture(brighter, dpi, ffmpeg, rotation, progress)
                if deep:
                    # The review TIFF and its rotation tools use the scanner's
                    # 8-bit encoding. Convert the linear RGB before comparing.
                    encoded = stage / "review-rgb.tiff"
                    subprocess.run([tool("tificc"), "-w8", "-t1", f"-i{linear}", f"-o{display}",
                                    brighter, encoded], check=True)
                    brighter = encoded
                new_low, new_high, new_detail = preview_levels(brighter, ffmpeg)
                if new_detail and new_low < 245 and (not detail or
                        (new_high > high and new_high - new_low >= high - low)):
                    image, exposure = brighter, DARK_PREVIEW_EV if longer else 0.0
                    detail = True
            else:
                stage_note("The driver does not offer a longer scanner exposure.")
            if not detail:
                raise ValueError(f"Slot {frame} has no measurable detail in the dark preview. "
                                 "Check that a mounted slide shows an image against a light. "
                                 "Restart the launcher with the holder out for calibration, "
                                 "then try one known-good slide in slot 1.")

        # Publish files before checkpointing them. A failed retry leaves the
        # previous TIFF and its session entry available for another attempt.
        ev = state.brightness(frame, preview_ev=exposure) if state else exposure
        candidate = stage / "review.jpg"
        write_preview_jpeg(image, candidate, ffmpeg, metadata, soft, ev - exposure)
        if image == prior:
            output = prior
        else:
            tag_saved(metadata, image)
            output = new_scan_path(scan_name(datetime.now(), "preview", frame), image, parent)
        jpeg = preview_jpeg_path(output)
        jpeg.parent.mkdir(exist_ok=True)
        try:
            candidate.replace(jpeg)
            if state:
                state.update(**{key: {**state.data[key], str(frame): output.name}},
                             preview_exposure={**state.data.get("preview_exposure", {}), str(frame): exposure})
        except OSError:
            if output != prior:
                output.unlink(missing_ok=True)
                jpeg.unlink(missing_ok=True)
            raise
        saved[frame] = output
        if prior and prior != output:
            prior.unlink(missing_ok=True)
            preview_jpeg_path(prior).unlink(missing_ok=True)
        print(f"Saved {output}")


def scan_slots(scanner, ffmpeg, slots, preset, label, dpi, mode, factory, metadata, rotations, saved,
               autofocus, preview_dir=None, soft=False, preview_focus=None, state=None):
    for index, frame in enumerate(slots, 1):
        position = f"Slot {frame}"
        if state and preset != "preview":
            number = state.data.get("frame_numbers", {}).get(str(frame))
            if number is not None:
                position += f" → Frame {number:02d}"
        stage_heading(f"{label}  ·  {position}  ·  {dpi} dpi")
        if len(slots) > 1:
            stage_note(f"{index} of {len(slots)} this holder")
        if state:
            state.update(stage=f"{label} · slot {frame} · positioning")
        scanner.set_option("frame", frame)
        scanner.set_option("mode", mode)
        scanner.set_option("resolution", dpi)
        scanner.set_option("infra-red", int(preset == "dust"))
        ev = state.brightness(frame) if preset != "preview" and state else 0.0
        percent = round(100 * 2 ** ev)
        hardware = scanner.set_option("exposure", percent, optional=True)
        if preset != "preview" and state:
            state.data.setdefault("optical_exposure", {})
            state.remember("optical_exposure", frame, hardware)
            if ev:
                method = f"RGB scanner exposure {percent}%" if hardware else "digital adjustment"
                stage_note(f"Brightness {ev:+.1f} EV · {method}.")

        def measure_focus(sweep_ev):
            if state:
                state.update(stage=f"{label} · slot {frame} · autofocus")
            stage_note(f"Autofocusing on the center of slot {frame}…")
            with film_animation(frame) as progress:
                position = scanner.autofocus(progress)
            if position is None:
                stage_note("Too little detail for autofocus. Using nominal focus.")
            else:
                if preview_focus is not None:
                    preview_focus[frame] = position
                if state and preset == "preview":
                    state.update(focus={**state.data["focus"], str(frame): position},
                                 focus_exposure={**state.data.get("focus_exposure", {}), str(frame): sweep_ev})
                elif state:
                    state.remember("focus", frame, position)
                stage_note(f"Focus set to {position:+d}.", status=True)
            return position

        retry_focus = None
        if autofocus and preview_focus is not None and frame in preview_focus and not allowed_focus(preview_focus[frame]):
            stage_note(f"Saved focus for slot {frame} is outside the current limit. Measuring near center.")
            del preview_focus[frame]
            if state and preset == "preview":
                key = str(frame)
                state.update(focus={k: v for k, v in state.data["focus"].items() if k != key},
                             focus_exposure={k: v for k, v in state.data.get("focus_exposure", {}).items() if k != key})
        if autofocus and preview_focus is not None and frame in preview_focus:
            position = preview_focus[frame]
            scanner.set_option("focus-position", position)
            stage_note(f"Applied saved focus {position:+d} for slot {frame}.", status=True)
        elif autofocus and measure_focus(ev if hardware else 0.0) is None:
            retry_focus = measure_focus
        if state:
            state.update(stage=f"{label} · slot {frame} · capture")
        if preset == "preview":
            save_preview(scanner, ffmpeg, frame, dpi, rotations[frame], metadata, soft, preview_dir,
                         saved, state, retry_focus)
        else:
            scan_frame(scanner, ffmpeg, preset, frame, dpi, factory, metadata,
                       len(slots) > 1, preview_dir, rotations[frame], saved, soft, state)
        try:
            capacity = scanner.holder_capacity()  # the TIFF is saved before reporting a parking fault
            remaining = slots[index:]
            if remaining and (capacity <= 1 or max(remaining) > capacity):
                raise ValueError("The holder no longer has the remaining selected slots.")
        except ValueError as error:
            raise ValueError(f"Slot {frame} saved. Transport check failed. Batch stopped. {error}") from error


def write_contact_sheet(folder):
    filenames = [path.name for _, path in sorted(production_frames(folder))]
    if not filenames:
        return None
    target = folder / "contactsheet.jpg"
    with tempfile.TemporaryDirectory(prefix=".contactsheet-", dir=folder) as directory:
        staged = Path(directory) / target.name
        renderer = SUPPORT / "Software" / "minolta-contact-sheet"
        result = subprocess.run([renderer, folder.resolve(), staged.resolve()],
                                input=json.dumps(filenames), capture_output=True, text=True)
        if result.returncode:
            raise ValueError(result.stderr.strip() or "JPEG rendering failed.")
        staged.replace(target)
    return target


def next_holder(completed):
    folder = completed.batch_folder
    stage_heading("Next holder")
    while True:
        if folder.is_dir():
            stage_note(f"{folder.name}  ·  Next frame {completed.highest_frame() + 1:02d}")
            choices = "C continue here   N contact sheet + new folder   Q exit"
        else:
            stage_note(f"The previous folder is missing: {folder.name}")
            choices = "N new folder   Q exit"
        answer = input(styled(choices, "1;36", sys.stdout) + "  ").strip().lower()
        if answer in ("n", "new"):
            if folder.is_dir():
                try:
                    stage_note("Preparing contact sheet…")
                    sheet = write_contact_sheet(folder)
                except (OSError, ValueError) as error:
                    stage_note(f"Could not save contact sheet. {error}")
                    continue
                if sheet:
                    stage_note(f"Saved {sheet}", status=True)
                else:
                    stage_note("No production TIFFs in this folder.")
            return "new", None
        if answer in ("q", "exit"):
            return "exit", None
        if answer in ("c", "continue") and folder.is_dir():
            default = completed.data["settings"]["slots"]
            while True:
                value = input(f"Occupied slots [{default}] · Return to reuse, or Q to go back: ").strip()
                if value.lower() == "q":
                    break
                try:
                    slots = holder_slots(value or default)
                    return "continue", ",".join(map(str, slots))
                except ValueError as error:
                    print(error)


def run():
    parser = argparse.ArgumentParser(prog="CrazyDimageScanElite5400.command",
                                     description="Scan occupied slots in one Minolta holder to TIFF.")
    parser.add_argument("preset", choices=[*PRESETS, "factory"], nargs="?")
    parser.add_argument("slots", nargs="?", help="Occupied slots, e.g. 1 or 1-3,5 (slides 1-4, film strip 1-6)")
    parser.add_argument("--rotate", type=int, choices=tuple(ROTATION_FILTERS),
                        help="Initial clockwise rotation in degrees for all slots (default 0)")
    parser.add_argument("--date", help="Original photo date for these slots: YYYY, YYYY-MM or YYYY-MM-DD")
    parser.add_argument("--caption", help="Optional caption shared by these slots")
    parser.add_argument("--job", help="Factory Job category/name, e.g. Default/Default")
    parser.add_argument("--bits", type=int, choices=[8, 16], help="Standard factory Job color depth")
    parser.add_argument("--prompt-holder", action="store_true", help="Pause before initialization and again for holder insertion")
    parser.add_argument("--autofocus", action=argparse.BooleanOptionalAction, default=None,
                        help="Focus each slot before scanning and reuse its measured preview focus in this batch (default on)")
    parser.add_argument("--auto-tone", "--soft-contrast", dest="soft_contrast", action=argparse.BooleanOptionalAction, default=None,
                        help="Apply per-frame auto levels and convert the preview JPEG and final production TIFF to sRGB (default on)")
    preview_options = parser.add_mutually_exclusive_group()
    preview_options.add_argument("--preview-first", dest="preview_first", action="store_true",
                                 help="Preview the occupied slots and confirm a selection before production")
    preview_options.add_argument("--no-preview-first", dest="preview_first", action="store_false",
                                 help="Scan the chosen slots directly")
    parser.set_defaults(preview_first=None)
    parser.add_argument("--demo", action="store_true", help="Show the scan animation without opening the scanner")
    args = parser.parse_args()
    if args.demo:
        stage_heading("Animation preview (scanner offline).", welcome=True)
        with film_animation(1) as progress:
            for step in range(11):
                if progress:
                    progress("Reading", step, 10)
                time.sleep(0.2)
        return
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    home = terminal and args.preset is None
    with launcher_lock(ROOT):
        organize_batches(ROOT)
        state = choose_session(ROOT) if home else None
        if state:
            completed = run_batch(args, new_batch=True, state=state)
        elif not (args.prompt_holder or args.preset is None or terminal):
            run_batch(args)
            return
        else:
            if not welcome_scanner():
                return
            with initialized_scanner() as scanner:
                completed = run_batch(args, scanner)
        while home and completed:
            args = parser.parse_args([])
            if completed.batch_folder is None:
                completed = run_batch(args, new_batch=True, state=choose_session(ROOT))
                continue
            action, slots = next_holder(completed)
            if action == "exit":
                break
            if action == "continue":
                for key in OPTIONS:
                    setattr(args, key, completed.data["settings"][key])
                args.slots = slots
                completed = run_batch(args, new_batch=True, continuing=completed)
            else:
                completed = run_batch(args, new_batch=True)


def disk_preflight(dpi, mode, count, dust, factory):
    if not count:
        return
    channels = 3 if mode == "Color" else 6
    frame = ((5232*dpi + 5399)//5400) * ((7800*dpi + 5399)//5400) * channels
    output = int(factory[1]["xLength"]) * int(factory[1]["yLength"]) * channels if factory else frame
    # Raw backend cache, TIFF staging and conversion coexist with earlier saved frames.
    required = max(frame, output) * (max(2*count + 2, 6) if dust else count + 3)
    locations = [(ROOT, required)]
    tmp = Path("/tmp")  # The Avision backend spools the second exposure here.
    if tmp.stat().st_dev != ROOT.stat().st_dev:
        locations.append((tmp, 2 * frame))
    for directory, needed in locations:
        free = shutil.disk_usage(directory).free
        if free < needed:
            mib = 1024**2
            raise ValueError(f"Insufficient disk space at {directory}: {free//mib} MiB free, "
                             f"about {(needed+mib-1)//mib} MiB needed for this scan.")


def dust_output(folder, soft):
    return folder / (folder.name + ("_autotone.tiff" if soft else ".tiff"))


def captured_output(state, slot, dust, soft):
    published = state.published_image(slot)
    if published is not None and published.is_file():
        return published
    path = state.artifact("outputs", slot)
    if path is None:
        return None
    if dust:
        final = dust_output(path, soft)
        if final.is_file():
            return final
        if all((path / f"Pass-{i}.tiff").is_file() for i in (1, 2)):
            return path
    else:
        toned = path.with_stem(path.stem + "_autotone")
        if soft and toned.is_file():
            return toned
        if path.is_file():
            return path
    return None


def run_batch(args, scanner=None, *, new_batch=False, state=None, continuing=None):
    resuming = state is not None
    if resuming:
        for key in OPTIONS:
            setattr(args, key, state.data["settings"][key])
    prompt = scanner is not None or new_batch
    interactive_setup = args.preset is None and sys.stdin.isatty() and sys.stdout.isatty()
    terminal_menu = interactive_setup and os.environ.get("TERM", "dumb") not in ("", "dumb")
    if terminal_menu:
        import curses
        from scan_terminal import configure

        try:
            curses.setupterm()
        except curses.error:
            terminal_menu = False
        if terminal_menu:
            start = curses.wrapper(configure, args, PRESETS, factory_paths(), factory_job,
                                   holder_slots, check_date, results_directory(ROOT))
            if args.session_warning:
                print(args.session_warning, file=sys.stderr)
            if not start:
                print("Closed batch setup.")
                return
    preset = args.preset
    interactive = preset is None
    if interactive:
        names = [*PRESETS, "factory"]
        for index, (label, dpi, mode) in enumerate(PRESETS.values(), 1):
            bits = 8 if mode == "Color" else 16
            print(f"  {index}. {label}  |  {dpi} dpi, {bits} bits per channel")
        print(f"  {len(names)}. Minolta factory Jobs  |  choose an original scan and output size")
        print("\nUse infrared cleaning for ordinary color negative or E-6 slide film.")
        print("For silver-based black-and-white film or Kodachrome, select Everyday or Archive.")
        selection = input("Choose a preset [2], or type exit (Q): ").strip().lower() or "2"
        if selection in ("exit", "q"):
            return
        if selection not in [str(i) for i in range(1, len(names) + 1)]:
            raise ValueError("Choose one of the numbered presets.")
        preset = names[int(selection) - 1]
    factory = None
    if preset == "factory":
        factory = factory_job(args.job, args.bits, interactive)
        job_id, job, bits = factory
        label = f"Minolta {job_id}"
        dpi, mode = int(job["inputRes"]), ("Color" if bits == 8 else "16bit Color")
        tool("ffmpeg")
        print(f"{label}: capture {dpi} dpi; export {job['xLength']} x {job['yLength']} pixels "
              f"at {job['outputRes']} dpi ({bits}-bit RGB per channel).")
    else:
        if args.job is not None or args.bits is not None:
            raise ValueError("--job and --bits apply only to factory Jobs.")
        label, dpi, mode = PRESETS[preset]
    selection = args.slots
    if interactive:
        selection = input("Occupied slots (film 1-6, slides 1-4; e.g. 1-3,5) [1]: ").strip()
    slots = holder_slots(selection or "1")
    taken, caption = args.date, args.caption
    if interactive and taken is None:
        taken = input("Original photo date for these slots (YYYY, YYYY-MM or YYYY-MM-DD; Return to skip): ")
    if interactive and caption is None:
        caption = input("Caption for these slots (Return to skip): ")
    metadata = metadata_command((taken or "").strip(), (caption or "").strip())

    if interactive and preset != "preview" and args.preview_first is None:
        answer = input("Preview first and choose frames before the full scan? [Y/n]: ").strip().lower()
        if answer not in ("", "y", "yes", "n", "no"):
            raise ValueError("Use Y or N for Preview first.")
        args.preview_first = answer not in ("n", "no")
    rotations = dict.fromkeys(slots, args.rotate or 0)
    dust = preset == "dust"
    ffmpeg = tool("ffmpeg")
    if dust and not (SUPPORT / "Software" / "dust-env" / "bin" / "python").is_file():
        raise ValueError("The Dust preset needs its OpenCV environment in Scanner Files/Software/dust-env.")
    soft = args.soft_contrast is not False
    reviewed = bool(args.preview_first and preset != "preview")
    with saved_files() as (previews, scans):
        if not state:
            folder = None
            if reviewed or preset == "preview":
                preview_root = ROOT / "Previews"
                preview_root.mkdir(exist_ok=True)
                folder = new_scan_path(datetime.now().strftime("%Y%m%d_%Hh%Mm%Ss_preview"), parent=preview_root)
            settings = {key: getattr(args, key) for key in OPTIONS}
            settings.update(preset=preset, slots=",".join(map(str, slots)), date=taken, caption=caption,
                            job=factory[0] if factory else None, bits=factory[2] if factory else None)
            state = BatchSession.create(ROOT, settings, rotations, folder, continuing=continuing)
        rotations = {int(k): v for k, v in state.data["rotations"].items()}
        focus = {int(k): v for k, v in state.data["focus"].items()}
        selected = state.data["selected"]
        for slot in slots:
            path = state.artifact("previews", slot)
            if path and path.is_file():
                previews[slot] = path
            path = captured_output(state, slot, dust, state.needs_render(slot, soft and preset != "preview"))
            if path:
                (previews if preset == "preview" else scans)[slot] = path
        turn = state.data.get("turn")
        if turn:
            slot = turn["slot"]
            path = previews[slot]
            if path.stat().st_ino != turn["inode"]:
                rotations[slot] = turn["angle"]
            write_preview_jpeg(path, preview_jpeg_path(path), ffmpeg, metadata, soft, state.render_ev(slot, preview=True))
            state.data["rotations"][str(slot)] = rotations[slot]
            state.update(turn=None)
        if selected is None or preset == "preview":
            # Older versions recorded blank previews as completed. Reuse the TIFF
            # as the meter reading, then acquire only the longer exposure.
            for slot, path in list(previews.items()):
                if (resuming and str(slot) not in state.data.get("preview_exposure", {}) and
                        preview_levels(path, ffmpeg)[1] <= DARK_PREVIEW_WHITE):
                    del previews[slot]
                    continue
                refresh = resuming and str(slot) in state.data.get("brightness", {})
                if refresh or not preview_jpeg_path(path).is_file():
                    write_preview_jpeg(path, preview_jpeg_path(path), ffmpeg, metadata, soft,
                                       state.render_ev(slot, preview=True))
        if reviewed and selected is None and state.folder:
            state.folder.mkdir(parents=True, exist_ok=True)
        if not reviewed:
            selected = slots
        saved = previews if preset == "preview" else scans
        pending = [slot for slot in (selected if selected is not None else slots) if slot not in saved]
        need_film = selected is None or bool(pending)
        need_eject = not state.data["ejected"]
        if resuming and need_film and not confirmed("resume with the same film in the same slot order"):
            return
        if resuming and not need_film and need_eject:
            while True:
                answer = input("All frames captured. Holder already out [O], eject same holder [E], or quit [Q]? ").strip().lower()
                if answer == "o":
                    state.update(ejected=True)
                    need_eject = False
                    break
                if answer == "e":
                    break
                if answer == "q":
                    return
        if need_film and state.data["ejected"]:
            state.update(ejected=False)
            need_eject = True
        if selected is not None:
            state.reserve_frames(selected)
            disk_preflight(dpi, mode, len(pending), dust, factory)
        if need_film or need_eject:
            if scanner is None and new_batch and not scanner_on_usb() and not welcome_scanner():
                return
            hardware = nullcontext(scanner) if scanner is not None else initialized_scanner()
        else:
            hardware = nullcontext(None)
        finishing = finish_dust_batch(scans, metadata, dpi, soft, state) if dust else nullcontext()
        try:
            with finishing, hardware as device:
                if need_film and not load_holder(device, slots, prompt):
                    if not resuming:
                        state.complete(cleanup=True)
                    return
                if reviewed and selected is None:
                    missing = [slot for slot in slots if slot not in previews]
                    preview_label, preview_dpi, preview_mode = PRESETS["preview"]
                    disk_preflight(preview_dpi, preview_mode, len(missing), False, None)
                    scan_slots(device, ffmpeg, missing, "preview", preview_label, preview_dpi, preview_mode,
                               None, metadata, rotations, previews, args.autofocus is not False, state.folder,
                               soft, focus, state)
                    ordered = [(slot, previews[slot]) for slot in slots]
                    previews.clear()
                    previews.update(ordered)
                    state.update(stage="Preview review")
                    selected = review_selection(previews, ffmpeg, f"{label} at {dpi} dpi", rotations,
                                                metadata, soft, state)
                    state.update(selected=selected)
                    if selected:
                        capacity = device.holder_capacity()
                        if capacity <= 1 or max(selected) > capacity:
                            raise ValueError("The loaded holder no longer matches the confirmed slots.")
                    pending = [slot for slot in selected if slot not in saved]
                    state.reserve_frames(selected)
                    disk_preflight(dpi, mode, len(pending), dust, factory)
                if pending:
                    scan_slots(device, ffmpeg, pending, preset, label, dpi, mode, factory, metadata, rotations,
                               saved, args.autofocus is not False, soft=soft, preview_focus=focus, state=state)
                if need_eject:
                    state.update(stage="Ejection")
                    stage_heading("Ejection")
                    try:
                        device.eject()
                    except (ValueError, OSError) as error:
                        raise ValueError(f"Holder release unconfirmed. {error}") from error
                    state.update(ejected=True, stage="Finishing saved images")
            if scans and not dust:
                bits = factory[2] if factory else (8 if mode == "Color" else 16)
                output_dpi = factory[1]["outputRes"] if factory else dpi
                for slot, path in scans.items():
                    raw = state.artifact("outputs", slot)
                    if path == raw and state.needs_render(slot, soft):
                        scans[slot] = write_soft_tiff(raw, metadata, output_dpi, bits,
                                                     ev=state.render_ev(slot), auto=soft,
                                                     optical=state.optical_exposure(slot))
            for slot in selected:
                final = saved.get(slot)
                if final is None or not final.is_file():
                    raise ValueError(f"Slot {slot} has no finished TIFF. Session kept for recovery.")
                if preset == "preview":
                    continue
                saved[slot] = publish_frame(state, slot, final)
                raw = state.artifact("outputs", slot)
                if dust:
                    for captured in (raw / "Pass-1.tiff", raw / "Pass-2.tiff", dust_output(raw, state.needs_render(slot, soft))):
                        captured.unlink(missing_ok=True)
                    if raw.is_dir() and all(item.name == ".DS_Store" for item in raw.iterdir()):
                        (raw / ".DS_Store").unlink(missing_ok=True)
                        raw.rmdir()
                else:
                    raw.unlink(missing_ok=True)
                    if state.needs_render(slot, soft):
                        raw.with_stem(raw.stem + "_autotone").unlink(missing_ok=True)
            cleanup = reviewed and bool(selected)
            state.complete(cleanup)
            if cleanup:
                previews.clear()
            stage_note(f"Batch complete. {len(selected)} slot(s) saved." if selected else
                       "Review finished. Previews kept.", status=True)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f"Session saved · {state.data['stage']}. Reopen CrazyDimageScanElite5400 to resume.", file=sys.stderr)
            try:
                state.update(error=str(error))
            except OSError:
                pass
            raise
    return state


def scan_frame(scanner, ffmpeg, preset, frame, dpi, factory, metadata, multiple, preview_dir, rotation, saved, soft=False, state=None):
    key = "previews" if preview_dir else "outputs"
    reserved = state.artifact(key, frame) if state else None
    parent = preview_dir or (state.capture_parent if state else ROOT)
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".minolta-scan-", dir=ROOT) as temp:
        stage = Path(temp)
        name = scan_name(datetime.now(), preset, frame, factory)
        if preset != "dust":
            image = stage / "scan.tiff"
            with film_animation(frame) as progress:
                scanner.capture(image, dpi, ffmpeg, 0 if factory else rotation, progress)
            if factory:
                _, job, bits = factory
                rendered = stage / "job.tiff"
                try:
                    render_factory_job(image, rendered, job, bits, rotation)
                except (OSError, subprocess.CalledProcessError):
                    recovered = new_scan_path(name + "_capture", image)
                    saved[frame] = recovered
                    print(f"Job export failed. Saved original capture at {recovered}", file=sys.stderr)
                    tag_saved(metadata, recovered)
                    raise
                image = rendered
            tag_saved(metadata, image)
            if state:
                if reserved is None:
                    reserved = parent / (name + ".tiff")
                    index = 1
                    while reserved.exists() or reserved.with_stem(reserved.stem + "_autotone").exists():
                        index += 1
                        reserved = parent / f"{name}_{index:02d}.tiff"
                    state.remember(key, frame, reserved.name)
                os.link(image, reserved)
                output = reserved
            else:
                output = new_scan_path(name, image, preview_dir)
            saved[frame] = output
            if soft:
                print(f"Captured slot {frame} for Auto tone.")
            else:
                print(f"Saved {output}")
            return

        result = reserved or new_scan_path(name, parent=parent)
        if state and reserved is None:
            state.remember(key, frame, result.name)
        if reserved:
            result.mkdir(exist_ok=True)
        first, second = result / "Pass-1.tiff", result / "Pass-2.tiff"
        if state:
            state.update(stage=f"Dust · slot {frame} · reading RGB and infrared")
        with film_animation(frame) as progress:
            scanner.capture(stage / "pass.tiff", dpi, ffmpeg, rotation, progress)
        (stage / "pass.tiff").rename(first)
        saved[frame] = result
        try:
            if state:
                state.update(stage=f"Dust · slot {frame} · writing second exposure")
            with film_animation(frame, cached=True) as progress:
                scanner.capture(stage / "pass.tiff", dpi, ffmpeg, rotation, progress)
            (stage / "pass.tiff").rename(second)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            tag_saved(metadata, first)
            raise ValueError(f"Second image for slot {frame} failed. First capture saved at {first}. {error}") from error
        tag_saved(metadata, first, second)
        print(f"Captured RGB and infrared for slot {frame}.", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"CrazyDimageScanElite5400: {error}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("Cancelled.")
