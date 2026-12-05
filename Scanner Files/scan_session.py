"""Small, durable checkpoints for a single film holder."""
import errno
import fcntl
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

STAMP = r"[0-9]{8}_[0-9]{2}h[0-9]{2}m[0-9]{2}s"
FOLDER = re.compile(STAMP + r"_preview(?:_[0-9]+)?")
FRAME_FILE = re.compile(r"_frame([0-9]+)(?:_[0-9]+)?(?:_autotone)?\.tiff?$", re.IGNORECASE)
BATCH_NAME = re.compile(STAMP + r"_(?:everyday|archive|dust|factory_[a-z0-9_]+)(?:_[0-9]+)?")
OPTIONS = ("preset", "slots", "rotate", "date", "caption", "job", "bits",
           "preview_first", "autofocus", "soft_contrast")


def production_frames(folder):
    for path in folder.iterdir():
        match = FRAME_FILE.search(path.name)
        if match and path.is_file():
            yield int(match[1]), path


def session_directory(root):
    return root / "Scanner Files" / "Sessions"


def results_directory(root):
    directory = root / "scanned"
    if directory.is_symlink():
        raise ValueError("The scanned folder was replaced by a link.")
    return directory


def organize_batches(root):
    # Called under the launcher lock, after any older running batch has exited.
    destination = results_directory(root)
    destination.mkdir(exist_ok=True)
    for folder in root.iterdir():
        if not BATCH_NAME.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        target = destination / folder.name
        if os.path.lexists(target) or not any(production_frames(folder)):
            continue
        folder.rename(target)


@contextmanager
def launcher_lock(root):
    directory = session_directory(root)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("CrazyDimageScanElite5400 is already open. Use its existing Terminal window.") from error
        yield


class BatchSession:
    def __init__(self, path, root, data):
        self.path, self.root, self.data = path, root, data

    @classmethod
    def create(cls, root, settings, rotations, folder=None, *, continuing=None):
        directory = session_directory(root)
        directory.mkdir(parents=True, exist_ok=True)
        data = dict(version=2, started=datetime.now().isoformat(timespec="seconds"),
                    settings=settings, folder=folder.name if folder else None,
                    rotations={str(k): v for k, v in rotations.items()}, focus={},
                    previews={}, outputs={}, frame_numbers={}, selected=None, ejected=False, stage="Batch setup")
        if continuing is not None:
            data.update(batch=continuing.batch_folder.name, frame_floor=continuing.highest_frame())
            if continuing.batch_folder.parent == results_directory(root):
                data["batch_parent"] = "scanned"
        state = cls(directory / (uuid4().hex + ".json"), root, data)
        state.save()
        return state

    def save(self):
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as file:
                tmp = Path(file.name)
                json.dump(self.data, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def update(self, **fields):
        self.data.update(fields)
        self.save()

    def remember(self, key, slot, value):
        self.data[key][str(slot)] = value
        self.save()

    def preview_exposure(self, slot):
        ev = self.data.get("preview_exposure", {}).get(str(slot), 0.0)
        if type(ev) not in (int, float) or not 0 <= ev <= 3:
            raise ValueError(f"Invalid saved preview exposure for slot {slot}.")
        return ev

    def exposure_proposal(self, slot, *, preview_ev=None):
        exposures = self.data.get("focus_exposure", {})
        if str(slot) in exposures:
            ev = exposures[str(slot)]
            if type(ev) not in (int, float) or not -2 <= ev <= 3 or (ev * 2) % 1:
                raise ValueError(f"Invalid saved autofocus exposure for slot {slot}.")
            return ev, "autofocus"
        return (self.preview_exposure(slot) if preview_ev is None else preview_ev), "preview"

    def brightness(self, slot, *, preview_ev=None):
        proposed, _ = self.exposure_proposal(slot, preview_ev=preview_ev)
        ev = self.data.get("brightness", {}).get(str(slot), proposed)
        if type(ev) not in (int, float) or not -2 <= ev <= 3 or (ev * 2) % 1:
            raise ValueError(f"Invalid saved brightness for slot {slot}.")
        return ev

    def render_ev(self, slot, *, preview=False):
        ev = self.brightness(slot)
        if preview or self.optical_exposure(slot):
            ev -= self.preview_exposure(slot)
        return ev

    def optical_exposure(self, slot):
        return self.data.get("optical_exposure", {}).get(str(slot), False)

    def needs_render(self, slot, auto):
        return auto or bool(self.brightness(slot) and not self.optical_exposure(slot))

    @property
    def folder(self):
        name = self.data["folder"]
        if name is None:
            return None
        if not isinstance(name, str) or not FOLDER.fullmatch(name):
            raise ValueError("Invalid preview folder in the saved session.")
        folder = self.root / "Previews" / name
        if folder.is_symlink() or folder.parent.is_symlink():
            raise ValueError("The saved preview folder was replaced by a link.")
        return folder

    @property
    def capture_parent(self):
        if self.data["version"] == 1:
            return self.root
        if self.data["settings"]["preset"] == "preview":
            return self.folder
        if not re.fullmatch(r"[a-f0-9]{32}", self.path.stem):
            raise ValueError("Invalid scan session ID.")
        directory = self.path.with_suffix("")
        if directory.is_symlink():
            raise ValueError("The capture directory was replaced by a link.")
        return directory

    @property
    def batch_folder(self):
        name = self.data.get("batch")
        if name is None:
            return None
        preset = self.data["settings"]["preset"]
        suffix = r"factory_[a-z0-9_]+" if preset == "factory" else re.escape(preset)
        if not re.fullmatch(STAMP + "_" + suffix + r"(?:_[0-9]+)?", name):
            raise ValueError("Invalid batch folder in the saved session.")
        parent = results_directory(self.root)
        if self.data.get("batch_parent") != "scanned":
            # Old checkpoints stored a basename. Prefer the original in a name conflict.
            if os.path.lexists(self.root / name) or not (parent / name).exists():
                parent = self.root
        folder = parent / name
        if folder.is_symlink():
            raise ValueError("The saved batch folder was replaced by a link.")
        return folder

    def highest_frame(self):
        highest = max(self.data.get("frame_numbers", {}).values(), default=0)
        highest = max(highest, self.data.get("frame_floor", 0))
        folder = self.batch_folder
        if folder is not None:
            for number, _ in production_frames(folder):
                highest = max(highest, number)
        return highest

    def reserve_frames(self, slots):
        # Older checkpoints already use the physical slot in their final filenames.
        if "frame_numbers" not in self.data or self.data["settings"]["preset"] == "preview":
            return
        numbers = self.data["frame_numbers"].copy()
        missing = [slot for slot in slots if str(slot) not in numbers]
        if missing:
            for number, slot in enumerate(missing, self.highest_frame() + 1):
                numbers[str(slot)] = number
            self.update(frame_numbers=numbers)

    def published_image(self, slot):
        folder = self.batch_folder
        if folder is None:
            return None
        raw = self.artifact("outputs", slot)
        if raw is None:
            return None
        stem = raw.stem
        if "frame_numbers" in self.data:
            number = self.data["frame_numbers"].get(str(slot))
            if number is None:
                return None
            if type(number) is not int or number < 1:
                raise ValueError("Invalid output frame number in the saved session.")
            stem = stem.rsplit("_frame", 1)[0] + f"_frame{number:02d}"
        final = folder / (stem + ".tiff")
        if final.is_symlink():
            raise ValueError("The saved image was replaced by a link.")
        return final

    def artifact(self, key, slot):
        name = self.data[key].get(str(slot))
        if name is None:
            return None
        preset = "preview" if key == "previews" else self.data["settings"]["preset"]
        pattern = STAMP + "_" + (r"factory_[a-z0-9_]+" if preset == "factory" else re.escape(preset))
        pattern += f"_frame{slot:02d}" + r"(?:_[0-9]+)?"
        if preset != "dust":
            pattern += r"\.tiff"
        if not isinstance(name, str) or not re.fullmatch(pattern, name):
            raise ValueError("Invalid saved scan filename.")
        parent = self.folder if key == "previews" else self.capture_parent
        if parent is None:
            raise ValueError("Missing preview folder in the saved session.")
        path = parent / name
        if path.is_symlink():
            raise ValueError(f"The saved scan was replaced by a link: {path}")
        return path

    def complete(self, cleanup):
        if cleanup and self.folder is not None:
            for slot in self.data["previews"]:
                image = self.artifact("previews", int(slot))
                image.with_suffix(".jpg").unlink(missing_ok=True)
                image.unlink(missing_ok=True)
            try:
                if set(p.name for p in self.folder.iterdir()) == {".DS_Store"}:
                    (self.folder / ".DS_Store").unlink()
                self.folder.rmdir()
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                    raise
        if self.data["version"] == 2 and self.data["settings"]["preset"] != "preview":
            try:
                self.capture_parent.rmdir()
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                    raise
        self.path.unlink()


def interrupted_sessions(root):
    sessions = []
    for path in session_directory(root).glob("*.json"):
        try:
            if path.is_symlink():
                raise ValueError("Unexpected link")
            data = json.loads(path.read_text())
            if data["version"] not in (1, 2) or any(k not in data["settings"] for k in OPTIONS):
                raise ValueError("Unknown format")
            state = BatchSession(path, root, data)
            for key in ("outputs", "previews"):
                for slot in data[key]:
                    state.artifact(key, int(slot))
                    if key == "outputs":
                        state.published_image(int(slot))
            sessions.append(state)
        except (ValueError, KeyError, TypeError, OSError) as error:
            print(f"Could not read saved session {path.name}: {error}", file=sys.stderr)
    return sorted(sessions, key=lambda s: s.data["started"], reverse=True)


def choose_session(root):
    sessions = interrupted_sessions(root)
    if not sessions:
        return None
    print("\nInterrupted scans")
    for number, state in enumerate(sessions, 1):
        d = state.data
        print(f"  {number}. {d['started'].replace('T', ' ')}  {d['settings']['preset']}  ·  "
              f"slots {d['settings']['slots']}  ·  {d['stage']}")
    while True:
        choice = input("R resume latest · number to resume · N new scan · Q exit: ").strip().lower()
        if choice in ("q", "exit"):
            raise SystemExit(0)
        if choice == "n":
            return None
        if choice == "r":
            choice = "1"
        if choice.isdecimal() and 1 <= int(choice) <= len(sessions):
            return sessions[int(choice) - 1]
