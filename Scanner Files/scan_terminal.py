"""Keyboard interface for the DiMAGE scan launcher."""

import curses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass
from pathlib import Path
from unicodedata import combining, east_asian_width


ENTER = ("\n", "\r", curses.KEY_ENTER)
ROTATION_LABELS = {0: "As scanned", 90: "90° right", 180: "180°", 270: "90° left"}
CURSOR_KEYS = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT,
               "D": curses.KEY_LEFT, "F": curses.KEY_END, "H": curses.KEY_HOME, "Z": curses.KEY_BTAB}
# VT application keypad sequences (SS3 p–y are 0–9).
KEYPAD_SS3 = dict(zip("pqrstuvwxyjklmnoMX", "0123456789*+,-./\r="))
KEYPAD_NAMES = {b"KEY_A1": "7", b"KEY_A3": "9", b"KEY_B2": "5", b"KEY_C1": "1", b"KEY_C3": "3",
                b"kpZRO": "0", b"kp5": "5", b"kpSUB": "-", b"kpADD": "+", b"kpCMA": ",",
                b"kpDOT": ".", b"kpDIV": "/", b"kpMUL": "*"}


BRAND = "CrazyDimageScanElite5400"
# Front panel of the upright FS-V4, from the hardware manual, page 7.
SCANNER_FRONT = (
    "              ________",
    "             /_______/|",
    "            .-------. |",
    "      Lamp -+-*  .-.| |",
    "     Power -+-(O)| || |",
    " Film door -+----| || |",
    "Quick Scan -+-(o)| || |",
    "     Eject -+-(o)'-'| |",
    "Focus dial -+-(@)   | /",
    "            '-------'/",
)
SMALL_FRONT = (
    "        .------.",
    "  Lamp -+-* .-.|",
    " Power -+-O | ||",
    "  Door -+---| ||",
    "  Scan -+-o | ||",
    " Eject -+-o '-'|",
    " Focus -+-@    |",
    "        '------'",
)
# On short terminals the front panel shares the header with the scanner name.
HEADER_FRONT = (" .------.", " |*  [-]|-- Door", " |oo [ ]|", " '------'")


def film_strip(width):
    return "▪ " * max(0, width // 2)


def interactive_output(stream):
    return stream.isatty() and os.environ.get("TERM", "") not in ("", "dumb")


def styled(text, codes, stream):
    if interactive_output(stream) and "NO_COLOR" not in os.environ:
        return f"\x1b[{codes}m{text}\x1b[0m"
    return text


def stage_heading(title, *, welcome=False):
    stream = sys.stdout
    if not interactive_output(stream):
        print(f"{BRAND} · {title}" if welcome else title, flush=True)
        return
    width = max(1, shutil.get_terminal_size().columns - 5)
    if welcome:
        print("\n  " + styled(film_strip(width), "2;36", stream))
        print("  " + styled(BRAND, "1;36", stream))
    else:
        print()
    for part in textwrap.wrap(title, width):
        print("  " + styled(part, "1", stream))
    print("  " + styled("─" * width, "2;36", stream), flush=True)


def stage_note(text, *, status=False):
    stream = sys.stdout
    if not interactive_output(stream):
        print(text, flush=True)
        return
    width = max(1, shutil.get_terminal_size().columns - 7)
    for index, part in enumerate(textwrap.wrap(text, width)):
        prefix = styled("  ● ", "1;36", stream) if status and index == 0 else "    "
        print(prefix + part, flush=True)


def connection_view(connected, *, illustrate=True):
    stream = sys.stdout
    status = "USB connected." if connected else "Scanner off or disconnected."
    note = ("Quit other scan apps and wait for a steady light." if connected
            else "Switch it on and check the USB cable.")
    if not illustrate or not interactive_output(stream):
        stage_note(status + " " + note, status=True)
        return
    width, height = shutil.get_terminal_size()
    art = SCANNER_FRONT if width >= 70 and height >= 20 else SMALL_FRONT
    art_width = max(map(len, art))
    left = width - art_width - 7
    if left >= 20:
        status_lines = textwrap.wrap(status, left - 2)
        lines = [*status_lines, *textwrap.wrap(note, left - 2)]
        for row in range(max(len(lines), len(art))):
            part = lines[row] if row < len(lines) else ""
            body = styled(part, "1;36", stream) if row < len(status_lines) else part
            diagram = styled(art[row], "36", stream) if row < len(art) else ""
            print("  " + body + " " * (left - len(part) + 2) + diagram)
    else:
        for part in art:
            print("  " + styled(part, "36", stream))
        stage_note(status, status=True)
        stage_note(note)


def action_prompt(action, quit_label):
    stream = sys.stdout
    if not interactive_output(stream):
        return f"Press Return to {action}, or Q to {quit_label}: "
    button = styled(" Return ", "1;7;36", stream)
    quit_key = styled(" Q ↵ ", "1;7", stream)
    return f"  {button} {action}    {quit_key} {quit_label}  "


@dataclass
class Paste:
    text: str


def pasted_text(screen):
    # Read a paste as one edit. Embedded line breaks must not submit the form.
    end = "\x1b[201~"
    chars = []
    screen.timeout(1000)
    while True:
        try:
            char = screen.get_wch()
        except curses.error:
            break
        if isinstance(char, str):
            chars.append(char)
            if char == "~" and "".join(chars[-len(end):]) == end:
                del chars[-len(end):]
                break
    content = " ".join("".join(chars).strip("\r\n").splitlines())
    return Paste("".join(char for char in content if char.isprintable()))


def read_key(screen):
    key = screen.get_wch()
    if isinstance(key, int):
        return KEYPAD_NAMES.get(curses.keyname(key), key)
    if key != "\x1b":
        return key
    # Some Terminal profiles send CSI arrows even when terminfo expects SS3.
    # ncurses returns their leading Escape separately. Consume the entire sequence.
    screen.timeout(100)
    try:
        try:
            prefix = screen.get_wch()
        except curses.error:
            return "\x1b"
        if prefix not in ("[", "O"):
            if isinstance(prefix, str):
                curses.unget_wch(prefix)
            else:
                curses.ungetch(prefix)
            return "\x1b"
        sequence = ""
        while len(sequence) < 32:
            char = screen.get_wch()
            if not isinstance(char, str):
                return None
            sequence += char
            if "@" <= char <= "~":
                if prefix == "O" and sequence in KEYPAD_SS3:
                    return KEYPAD_SS3[sequence]
                if prefix == "[" and sequence == "200~":
                    return pasted_text(screen)
                if sequence == "3~":
                    return curses.KEY_DC
                return CURSOR_KEYS.get(char)
    except curses.error:
        return None
    finally:
        screen.timeout(-1)


def line(screen, row, column, value, style=0, limit=None):
    height, width = screen.getmaxyx()
    if row < 0 or row >= height or column >= width - 1:
        return
    available = width - column - 1
    if limit is not None:
        available = min(available, limit)
    for index, character in enumerate(value):
        if not combining(character):
            available -= 2 if east_asian_width(character) in ("W", "F") else 1
        if available < 0:
            value = value[:index]
            break
    screen.addstr(row, column, value, style)


CHECKBOXES = ("Preview first", "Autofocus", "Auto tone")


def accent():
    # Pair 1 is the scanner's cyan. Monochrome terminals fall back to plain attributes.
    return curses.color_pair(1) if curses.has_colors() else 0


def hints(screen, row, pairs, bar=False):
    # Key hints: bold keys with quieter labels. The footer variant is a full-width bar.
    _, width = screen.getmaxyx()
    base = curses.A_REVERSE if bar else 0
    if bar:
        line(screen, row, 0, " " * width, base)
    column = 2
    for key, label in pairs:
        size = len(key) + 1 + len(label)
        if column + size > width - 1:
            break
        line(screen, row, column, key, base | curses.A_BOLD | (0 if bar else accent()))
        line(screen, row, column + len(key) + 1, label, base | (0 if bar else curses.A_DIM))
        column += size + 2


def page(screen, title, main=False, status=""):
    screen.erase()
    height, width = screen.getmaxyx()
    tint = accent()
    brand = BRAND
    # A strip of film perforations across the top edge.
    line(screen, 0, 2, film_strip(width - 4), tint | curses.A_DIM)
    line(screen, 1, 2, brand, tint | curses.A_BOLD)
    if status and width - 3 - len(status) > len(brand) + 4:
        line(screen, 1, width - 3 - len(status), status, curses.A_DIM)
    line(screen, 2, 2, title, curses.A_BOLD)
    line(screen, 3, 2, "─" * max(0, width - 5), tint | curses.A_DIM)
    if height < 16 or width < 44:
        line(screen, 5, 1, "Enlarge Terminal to 44 columns × 16 lines.")
        line(screen, 7, 1, "Q  Quit" if main else "Esc  Back", curses.A_BOLD)
        return False
    return True


def menu(screen, title, rows, selected, details=(), main=False):
    while True:
        fits = page(screen, title, main)
        height, width = screen.getmaxyx()
        if fits:
            tint = accent()
            count = height - 10 - len(details)
            row_width = width - 5
            if main:
                for art in (SCANNER_FRONT, SMALL_FRONT):
                    art_left = width - max(map(len, art)) - 3
                    if len(art) <= count and art_left - 4 >= 40:
                        for y, part in enumerate(art, 4):
                            line(screen, y, art_left, part, tint)
                        row_width = art_left - 4
                        break
                else:
                    stamp_width = max(map(len, HEADER_FRONT)) + 1
                    for y, part in enumerate(HEADER_FRONT):
                        line(screen, y, width - stamp_width - 2, part.ljust(stamp_width), tint)
            # Keep Start scan and Exit on screen while the settings scroll.
            action_count = 2 if main else 0
            settings_end = len(rows) - action_count
            label_width = max((len(label) for label, value, _ in rows if value and label not in CHECKBOXES), default=0)
            stacked = not main and any(value and label_width + 2 + len(value) > row_width - 2
                                       for _, value, _ in rows)
            row_height = 2 if stacked else 1
            visible = min(settings_end, (count - action_count) // row_height)
            top = max(0, min(selected - visible + 1, settings_end - visible))
            entries = list(range(top, top + visible))
            entries.extend(range(settings_end, len(rows)))
            for offset, index in enumerate(entries):
                label, value, _ = rows[index]
                gap = int(main and index >= settings_end and count > len(rows))
                row = 4 + offset * row_height + gap
                checkbox = label in CHECKBOXES
                if stacked:
                    focused = index == selected
                    if focused:
                        line(screen, row, 2, ("› " + label).ljust(row_width),
                             curses.A_REVERSE | tint, limit=row_width)
                    else:
                        line(screen, row, 4, label)
                    line(screen, row + 1, 6, value, tint, limit=row_width - 4)
                elif main and label == "Start scan":
                    focused = index == selected
                    button = " ▶  Start scan  "
                    if focused:
                        button = ("› " + button).ljust(row_width)
                    line(screen, row, 2 if focused else 4, button,
                         curses.A_BOLD | curses.A_REVERSE | tint, limit=row_width - (0 if focused else 2))
                elif index == selected:
                    entry = f"{label:<{label_width}}  {value}" if value else label
                    if checkbox:
                        entry = f"{value} {label}"
                    line(screen, row, 2, ("› " + entry).ljust(row_width),
                         curses.A_REVERSE | tint, limit=row_width)
                elif checkbox:
                    line(screen, row, 4, value, tint | curses.A_BOLD)
                    line(screen, row, 5 + len(value), label, 0, limit=row_width - len(value) - 3)
                elif value:
                    line(screen, row, 4, label, limit=row_width - 2)
                    line(screen, row, 6 + label_width, value, tint, limit=row_width - label_width - 4)
                else:
                    line(screen, row, 4, label, limit=row_width - 2)
            if top:
                line(screen, 4, row_width + 2, "↑", curses.A_DIM)
            if top + visible < settings_end:
                line(screen, 3 + visible * row_height, row_width + 2, "↓", curses.A_DIM)
            for index, detail in enumerate(details):
                line(screen, height - 5 - len(details) + index, 2, detail, curses.A_DIM)
            if visible < settings_end:
                line(screen, height - 5, 2, f"{selected + 1} of {len(rows)}", curses.A_DIM)
            for index, part in enumerate(textwrap.wrap(rows[selected][2], width - 5)[:2]):
                line(screen, height - 4 + index, 2, part)
            action = [("Q", "exit"), ("D", "date")] if main else [("Esc", "back")]
            hints(screen, height - 1, [("↑↓", "move"), ("Return", "select"), *action], bar=True)
        screen.refresh()
        key = read_key(screen)
        if key in ("q", "Q") or (key == "\x1b" and not main):
            return None, ""
        if not fits:
            continue
        if main and key in ("d", "D"):
            return next(index for index, row in enumerate(rows) if row[0] == "Photo date"), ""
        if main and rows[selected][0] in ("Photo date", "Occupied slots"):
            if isinstance(key, Paste) and key.text:
                return selected, key.text
            if isinstance(key, str) and key.isdecimal():
                return selected, key
        if key in (curses.KEY_UP, curses.KEY_BTAB):
            selected = (selected - 1) % len(rows)
        elif key in (curses.KEY_DOWN, "\t"):
            selected = (selected + 1) % len(rows)
        elif key in (curses.KEY_HOME, curses.KEY_END):
            selected = 0 if key == curses.KEY_HOME else len(rows) - 1
        elif key in ENTER or (key == " " and rows[selected][0] in CHECKBOXES):
            return selected, ""


def edit(screen, title, value, hint, validate, message="", initial_text=""):
    if initial_text:
        value = initial_text
    cursor = len(value)
    replace_on_type = bool(value) and not initial_text
    while True:
        fits = page(screen, title)
        _, width = screen.getmaxyx()
        if fits:
            for index, part in enumerate(textwrap.wrap(hint, width - 5)[:3]):
                line(screen, 5 + index, 2, part, curses.A_DIM)
            line(screen, 10, 2, "─" * max(0, width - 5), accent() | curses.A_DIM)
            # Reverse video marks the insertion point, including at the end of the line.
            start = 0 if replace_on_type else max(0, cursor - (width - 7) // 2)
            line(screen, 9, 2, value[start:], curses.A_REVERSE if replace_on_type else 0)
            before_cursor = value[start:cursor]
            if not replace_on_type:
                screen.move(9, 2)
                if before_cursor:
                    screen.addstr(before_cursor)
                screen.addstr(value[cursor:cursor + 1] or " ", curses.A_REVERSE)
            for index, part in enumerate(textwrap.wrap(message, width - 5)[:2]):
                line(screen, 11 + index, 2, part, curses.A_BOLD)
            hints(screen, screen.getmaxyx()[0] - 1,
                  [("Return", "save"), ("Esc", "back"), ("Ctrl-U", "clear")], bar=True)
        screen.refresh()
        key = read_key(screen)
        if key == "\x1b":
            return None
        if not fits:
            continue
        if key == curses.KEY_RESIZE:
            continue
        if key in ENTER:
            value = value.strip()
            try:
                validate(value)
                return value
            except ValueError as error:
                message = str(error)
                cursor = min(cursor, len(value))
                continue
        if isinstance(key, Paste):
            if not key.text:
                continue
            key = key.text
        if replace_on_type and (key in (curses.KEY_BACKSPACE, curses.KEY_DC, "\x7f", "\b")
                                or isinstance(key, str) and key.isprintable()):
            value, cursor = "", 0
        replace_on_type = False
        message = ""
        if key == "\x15":
            value, cursor = "", 0
        elif key in (curses.KEY_HOME, "\x01"):
            cursor = 0
        elif key in (curses.KEY_END, "\x05"):
            cursor = len(value)
        elif key == curses.KEY_LEFT:
            cursor = max(0, cursor - 1)
        elif key == curses.KEY_RIGHT:
            cursor = min(len(value), cursor + 1)
        elif key in (curses.KEY_BACKSPACE, "\x7f", "\b") and cursor:
            value = value[:cursor - 1] + value[cursor:]
            cursor -= 1
        elif key == curses.KEY_DC:
            value = value[:cursor] + value[cursor + 1:]
        elif isinstance(key, str) and key.isprintable():
            value = value[:cursor] + key + value[cursor:]
            cursor += len(key)


def configure(screen, args, presets, job_paths, read_job, parse_slots, check_date, output):
    # Keep arrow-key decoding, but request literal numbers on VT numeric keypads.
    if b"\x1b=" in (curses.tigetstr("smkx") or b""):
        sys.stdout.write("\x1b>")
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    try:
        return batch_setup(screen, args, presets, job_paths, read_job, parse_slots, check_date, output)
    finally:
        sys.stdout.write("\x1b[?2004l")
        sys.stdout.flush()


def load_session(path, presets, job_paths, parse_slots, check_date):
    defaults = {"preset": "everyday", "slots": "1", "date": "", "caption": "",
                "job": "Default/Default", "bits": 8, "preview_first": True, "autofocus": True,
                "soft_contrast": True, "rotation": 0}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    if not isinstance(saved, dict):
        return defaults
    for field in ("slots", "date", "caption", "preset", "job"):
        value = saved.get(field)
        if not isinstance(value, str) or (value and not value.isprintable()):
            continue
        if field == "preset" and value not in (*presets, "factory"):
            continue
        if field == "job" and value not in job_paths:
            continue
        try:
            if field == "slots":
                parse_slots(value)
            elif field == "date":
                check_date(value)
        except ValueError:
            continue
        defaults[field] = value
    if type(saved.get("rotation")) is int and saved["rotation"] in ROTATION_LABELS:
        defaults["rotation"] = saved["rotation"]
    if isinstance(saved.get("preview_first"), bool):
        defaults["preview_first"] = saved["preview_first"]
    if isinstance(saved.get("autofocus"), bool):
        defaults["autofocus"] = saved["autofocus"]
    if isinstance(saved.get("soft_contrast"), bool):
        defaults["soft_contrast"] = saved["soft_contrast"]
    if saved.get("bits") == 16 and not defaults["job"].startswith("EasyScan/"):
        defaults["bits"] = 16
    if defaults["preset"] == "factory" and defaults["job"] not in job_paths:
        defaults["preset"] = "everyday"
    return defaults


def save_session(path, settings):
    try:
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".minolta-settings-") as folder:
            pending = Path(folder) / path.name
            pending.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            pending.chmod(0o600)
            pending.replace(path)
    except OSError as error:
        return f"Could not remember these settings: {error.strerror or error}"
    return ""


def setup_screen():
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if curses.has_colors():
        try:
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
        except curses.error:
            pass


def batch_setup(screen, args, presets, job_paths, read_job, parse_slots, check_date, output):
    setup_screen()
    labels = {key: preset[0] for key, preset in presets.items()}
    labels["dust"] = "Infrared dust cleaning"
    if job_paths:
        labels["factory"] = "Minolta factory Jobs"
    session_file = Path(__file__).resolve().with_name(".last-session.json")
    saved = load_session(session_file, presets, job_paths, parse_slots, check_date)
    if (args.job or args.bits) and not job_paths:
        raise ValueError("Install the original Minolta Job files to use a factory preset.")
    preset = "factory" if args.job or args.bits else saved["preset"]
    slots = args.slots or saved["slots"]
    taken = saved["date"] if args.date is None else args.date
    caption = saved["caption"] if args.caption is None else args.caption
    job_id = args.job or saved["job"]
    bits = args.bits or (8 if job_id.startswith("EasyScan/") else saved["bits"])
    rotation = saved["rotation"] if args.rotate is None else args.rotate
    preview_first = saved["preview_first"] if args.preview_first is None else args.preview_first
    cli_autofocus = getattr(args, "autofocus", None)
    autofocus = saved["autofocus"] if cli_autofocus is None else bool(cli_autofocus)
    cli_soft = getattr(args, "soft_contrast", None)
    soft_contrast = saved["soft_contrast"] if cli_soft is None else cli_soft
    args.session_warning = ""
    selected = 0
    home = Path.home()
    folder = "~/" + str(output.relative_to(home)) if home in output.parents else str(output)

    def choose(title, options, current):
        rows = [(label, "", "") for label in options]
        index, _ = menu(screen, title, rows, options.index(current))
        return current if index is None else options[index]

    def settings():
        return {"preset": preset, "slots": slots, "date": taken, "caption": caption,
                "job": job_id, "bits": bits, "preview_first": preview_first, "autofocus": autofocus,
                "soft_contrast": soft_contrast, "rotation": rotation}

    while True:
        rows = [("Preset", labels[preset], "Choose the scan resolution, infrared cleaning or a factory Job.")]
        if preset == "factory":
            _, job, _ = read_job(job_id, bits, False, paths=job_paths)
            category, job_name = job_id.split("/", 1)
            rows.extend([("Job category", category, "Choose a group of original Minolta output layouts."),
                         ("Factory Job", job_name, "Choose an output layout from this category.")])
            if category != "EasyScan":
                rows.append(("Color depth", f"{bits} bits/channel", "Choose 8 or 16 bits per RGB channel."))
            capture = (f"{job['inputRes']} dpi  ·  {bits}-bit RGB/channel  ·  "
                       f"{job['xLength']} × {job['yLength']} px at {job['outputRes']} dpi")
        else:
            _, dpi, mode = presets[preset]
            depth = 8 if mode == "Color" else 16
            capture = f"{dpi} dpi  ·  {depth}-bit RGB/channel  ·  TIFF"
            if preset == "dust":
                capture += "  ·  Infrared on"
                rows[0] = (*rows[0][:2], "Use infrared for ordinary color negatives or E-6 slides.")
        rows.extend([
            ("Occupied slots", slots, "Film strip 1–6, slides 1–4. Enter one slot or a selection such as 1-3,5."),
            ("Photo date", taken or "Optional", "Type or paste the original film date for these slots. Use 1998, 1998-07 or 1998-07-14."),
            ("Caption", caption or "Optional", "A caption embedded in each TIFF from this batch."),
        ])
        if preset != "preview":
            rows.append(("Preview first", "[x]" if preview_first else "[ ]",
                         "Space or Return toggles 675 dpi previews. Choose frames before the full scan."))
        rows.append(("Autofocus", "[x]" if autofocus else "[ ]",
                     "Focus each slot before scanning. Production reuses that slot’s measured preview focus."))
        rows.append(("Auto tone", "[x]" if soft_contrast else "[ ]",
                     "Space or Return toggles per-frame levels and sRGB color for the preview JPEG and final TIFF."))
        rows.append(("Rotation", ROTATION_LABELS[rotation],
                     "Starting orientation for this batch. During review, L and R turn the highlighted frame."))
        rows.append(("Start scan", "", "Continue to the holder insertion prompt."))
        rows.append(("Exit", "", "Press Return to close CrazyDimageScanElite5400, or press Q anywhere on this page."))
        details = [capture, "Save to  " + folder]
        if args.session_warning:
            details.append(args.session_warning)
        selected, initial_text = menu(screen, "Batch setup", rows, selected, details, main=True)
        if selected is None:
            return False
        before_edit = settings()
        field, _, hint = rows[selected]
        if field == "Exit":
            return False
        if field == "Preset":
            choices = []
            for key, (_, dpi, mode) in presets.items():
                depth = 8 if mode == "Color" else 16
                hint = "Use for ordinary color negative or E-6 slide film." if key == "dust" else ""
                choices.append((labels[key], f"{dpi} dpi · {depth}-bit RGB/channel", hint))
            if job_paths:
                choices.append((labels["factory"], "Original output layouts", "Choose a Minolta category and Job."))
            keys = list(labels)
            index, _ = menu(screen, "Scan preset", choices, keys.index(preset))
            if index is not None:
                preset = keys[index]
        elif field == "Rotation":
            angles = list(ROTATION_LABELS)
            choices = [(ROTATION_LABELS[angle], "", "") for angle in angles]
            index, _ = menu(screen, "Batch rotation", choices, angles.index(rotation))
            if index is not None:
                rotation = angles[index]
        elif field == "Preview first":
            preview_first = not preview_first
        elif field == "Autofocus":
            autofocus = not autofocus
        elif field == "Auto tone":
            soft_contrast = not soft_contrast
        elif field == "Job category":
            categories = sorted({path.parent.name for path in job_paths.values()})
            new_category = choose(field, categories, category)
            if new_category != category:
                job_id = min(key for key in job_paths if key.startswith(new_category + "/"))
                if new_category == "EasyScan":
                    bits = 8
        elif field == "Factory Job":
            names = sorted(path.stem for path in job_paths.values() if path.parent.name == category)
            job_id = category + "/" + choose(field, names, job_name)
        elif field == "Color depth":
            bits = int(choose(field, ["8", "16"], str(bits)))
        else:
            message = ""
            if field == "Start scan":
                # Command-line values can reach this screen without a visit to the editor.
                for label, value, validate in (("Occupied slots", slots, parse_slots), ("Photo date", taken, check_date)):
                    try:
                        validate(value)
                    except ValueError as error:
                        selected = next(i for i, row in enumerate(rows) if row[0] == label)
                        field, _, hint = rows[selected]
                        message = str(error)
                        break
                else:
                    args.session_warning = save_session(session_file, settings())
                    args.preset, args.slots, args.date, args.caption = preset, slots, taken, caption
                    args.rotate = rotation
                    args.preview_first = preview_first
                    args.autofocus = autofocus
                    args.soft_contrast = soft_contrast
                    args.job, args.bits = (job_id, bits) if preset == "factory" else (None, None)
                    return True
            values = {"Occupied slots": (slots, parse_slots), "Photo date": (taken, check_date),
                      "Caption": (caption, str)}
            current, validate = values[field]
            changed = edit(screen, field, current, hint, validate, message, initial_text)
            if changed is not None:
                if field == "Occupied slots":
                    slots = changed
                elif field == "Photo date":
                    taken = changed
                else:
                    caption = changed
        updated = settings()
        if updated != before_edit:
            args.session_warning = save_session(session_file, updated)


def thumbnail(path, ffmpeg):
    # PPM carries both the RGB pixels and the scaled aspect ratio.
    ppm = subprocess.check_output([ffmpeg, "-nostdin", "-v", "error", "-i", str(path),
                                   "-vf", "scale=96:96:force_original_aspect_ratio=decrease",
                                   "-frames:v", "1", "-pix_fmt", "rgb24", "-c:v", "ppm",
                                   "-f", "image2pipe", "-"], stderr=subprocess.DEVNULL)
    magic, size, maximum, rgb = ppm.split(b"\n", 3)
    w, h = map(int, size.split())
    if magic != b"P6" or maximum != b"255" or min(w, h) <= 0 or len(rgb) != w * h * 3:
        raise ValueError("Invalid thumbnail.")
    return w, h, rgb


def draw_thumbnail(screen, thumb, top, left, height, width, color):
    w, h, rgb = thumb
    scale = min(width / w, 2 * height / h)
    cols, rows = max(1, round(w * scale)), max(1, round(h * scale / 2))
    left += (width - cols) // 2
    top += (height - rows) // 2
    ramp = " .:-=+*#%@"
    for row in range(rows):
        for col in range(cols):
            x = min(w - 1, (2 * col + 1) * w // (2 * cols))
            y = min(h - 1, (2 * row + 1) * h // (2 * rows))
            pos = 3 * (y * w + x)
            r, g, b = rgb[pos:pos + 3]
            if color:
                # The xterm cube has levels 0, 95, 135, 175, 215 and 255.
                qr, qg, qb = (0 if v < 48 else max(1, (v - 35) // 40) for v in (r, g, b))
                pair = 2 + 36 * qr + 6 * qg + qb
                screen.addch(top + row, left + col, " ", curses.color_pair(pair))
            else:
                gray = (299 * r + 587 * g + 114 * b) // 1000
                screen.addch(top + row, left + col, ramp[gray * (len(ramp) - 1) // 255])


def review_frames(screen, previews, ffmpeg, production, rotations, turn, stops, proposals, adjust):
    slots = list(previews)
    marked = set(slots)
    focus, shown = 0, slots[0]
    show_path = False
    thumbs = {}
    notice = ""
    setup_screen()
    color = curses.has_colors() and curses.COLORS >= 256 and curses.COLOR_PAIRS >= 218
    try:
        if color:
            for i in range(216):
                curses.init_pair(i + 2, 0, i + 16)
    except curses.error:
        color = False

    while True:
        fits = page(screen, "Choose frames for the production scan", status="675 dpi preview")
        height, width = screen.getmaxyx()
        tint = accent()
        if fits:
            if focus < len(slots):
                shown = slots[focus]
            if shown not in thumbs:
                try:
                    jpeg = previews[shown].with_suffix(".jpg")
                    thumbs[shown] = thumbnail(jpeg if jpeg.is_file() else previews[shown], ffmpeg)
                except (OSError, ValueError, subprocess.CalledProcessError):
                    thumbs[shown] = None
            # Frame list on the left, a film-frame viewer filling the rest.
            list_width = 20 if width < 72 else 26
            left, right, bottom = list_width + 3, width - 2, height - 4
            inner = right - left - 1
            items = [f"[{'x' if slot in marked else ' '}] Slot {slot}" for slot in slots]
            items.extend([f"Scan selected ({len(marked)})", "Finish & eject"])
            count = bottom - 3
            top = max(0, min(focus - count + 1, len(items) - count))
            for row, index in enumerate(range(top, min(top + count, len(items))), 4):
                item = items[index]
                if index == focus:
                    line(screen, row, 2, ("› " + item).ljust(list_width),
                         curses.A_REVERSE | tint, limit=list_width)
                elif index < len(slots):
                    on = slots[index] in marked
                    line(screen, row, 4, item[:3], tint | curses.A_BOLD if on else curses.A_DIM)
                    line(screen, row, 8, item[4:], 0 if on else curses.A_DIM, limit=list_width - 6)
                else:
                    line(screen, row, 4, item, curses.A_BOLD, limit=list_width - 2)
            if top:
                line(screen, 4, list_width + 2, "↑", curses.A_DIM)
            if top + count < len(items):
                line(screen, bottom, list_width + 2, "↓", curses.A_DIM)
            header = f"Slot {shown} · {stops[shown]:+.1f} EV"
            if inner >= 25:
                header = f"Slot {shown} · Scan {stops[shown]:+.1f} EV"
            if inner > len(header) + len(ROTATION_LABELS[rotations[shown]]) + 5:
                header += f" · {ROTATION_LABELS[rotations[shown]]}"
            title = f" {header} "[:max(0, inner - 1)]
            line(screen, 4, left, "┌─" + title + "─" * max(0, inner - 1 - len(title)) + "┐", tint)
            line(screen, 4, left + 2, title, curses.A_BOLD)
            for row in range(5, bottom):
                line(screen, row, left, "│", tint)
                line(screen, row, right, "│", tint)
            line(screen, bottom, left, "└" + "─" * inner + "┘", tint)
            ev, source = proposals[shown]
            proposal = f"Proposed {ev:+.1f} EV"
            lines = textwrap.wrap(f"{proposal} ({source})", width=inner)
            for row, part in enumerate(lines, 5):
                line(screen, row, left + 1, part, tint | curses.A_BOLD)
            image_top = 5 + len(lines)
            if thumbs[shown]:
                draw_thumbnail(screen, thumbs[shown], image_top, left + 1, bottom - image_top, inner, color)
            else:
                message = textwrap.wrap("No thumbnail. O opens the full-quality JPEG.", max(1, inner - 2))
                start = max(image_top, (image_top + bottom) // 2 - len(message) // 2)
                for row, part in enumerate(message[:bottom - start], start):
                    line(screen, row, left + 1 + (inner - len(part)) // 2, part, curses.A_DIM)
            selected = ", ".join(str(slot) for slot in slots if slot in marked) or "none"
            if notice:
                line(screen, height - 3, 2, notice, curses.A_BOLD)
            else:
                line(screen, height - 3, 2, f"{production}  ·  Selected: {selected}")
            hints(screen, height - 2, [("+/-", "EV"), ("A", "proposed"), ("0", "zero"), ("L/R", "rotate"),
                                       ("Space", "mark"), ("Return", "confirm")])
            hints(screen, height - 1, [("↑↓", "move"), ("O", "open"), ("P", "path"),
                                       ("Q", "finish & eject")], bar=True)
        if fits and show_path:
            page(screen, f"Saved paths · Slot {shown}", status="675 dpi preview")
            row = 5
            for label, path in (("Preview", previews[shown]),
                                ("Full-quality JPEG", previews[shown].with_suffix(".jpg"))):
                if row >= height - 2:
                    break
                line(screen, row, 2, label + ("" if path.exists() else "  (not found)"), tint | curses.A_BOLD)
                row += 1
                for part in textwrap.wrap(str(path), width - 5, break_on_hyphens=False):
                    if row >= height - 2:
                        break
                    line(screen, row, 2, part)
                    row += 1
                row += 1
            hints(screen, height - 1, [("Return/Esc", "back to review")], bar=True)
        screen.refresh()
        key = read_key(screen)
        if show_path:
            if key != curses.KEY_RESIZE:
                show_path = False
            continue
        if key in ("q", "Q", "\x1b"):
            return []
        if not fits:
            continue
        notice = ""
        if key in (curses.KEY_UP, curses.KEY_BTAB):
            focus = (focus - 1) % (len(slots) + 2)
        elif key in (curses.KEY_DOWN, "\t"):
            focus = (focus + 1) % (len(slots) + 2)
        elif key in (curses.KEY_HOME, curses.KEY_END):
            focus = 0 if key == curses.KEY_HOME else len(slots) + 1
        elif focus < len(slots) and key in ("+", "=", "-", "0", "a", "A"):
            try:
                adjust(shown, {"0": 0.0, "-": -0.5, "=": 0.5, "+": 0.5, "a": None}[key.lower()])
                thumbs.pop(shown, None)
                notice = f"Slot {shown} · Brightness {stops[shown]:+.1f} EV"
            except (OSError, ValueError, subprocess.CalledProcessError):
                notice = "Brightness update failed. Previous setting kept."
        elif focus < len(slots) and key in ("l", "L", "r", "R"):
            try:
                turn(shown, 90 if key.lower() == "r" else -90)
                thumbs.pop(shown, None)
            except (OSError, ValueError, subprocess.CalledProcessError):
                notice = "Rotation failed. Previous preview kept."
        elif key in ("p", "P"):
            show_path = True
        elif key in ("o", "O"):
            jpeg = previews[shown].with_suffix(".jpg")
            try:
                if not jpeg.exists():
                    raise FileNotFoundError(jpeg)
                subprocess.run(["/usr/bin/open", "-a", "Preview", str(jpeg)],
                               check=True, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.CalledProcessError):
                notice = f"Open {jpeg.name} in the printed preview folder."
        elif focus < len(slots) and (key == " " or key in ENTER):
            slot = slots[focus]
            if slot in marked:
                marked.remove(slot)
            else:
                marked.add(slot)
        elif key in ENTER:
            if focus == len(slots) + 1:
                return []
            if marked:
                return [slot for slot in slots if slot in marked]
            notice = "Mark at least one slot, or choose Finish & eject."
