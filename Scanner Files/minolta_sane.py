"""One Avision SANE session for the original Minolta DiMAGE Scan Elite 5400."""
import ctypes as c
import hashlib
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path


BACKEND = Path(__file__).resolve().parent / "Driver" / "libsane-minolta5400.so"
ROTATION_FILTERS = {0: "null", 90: "transpose=clock", 180: "hflip,vflip", 270: "transpose=cclock"}
Int, String, Handle = c.c_int, c.c_char_p, c.c_void_p
Ptr = c.POINTER
FocusProgress = c.CFUNCTYPE(None, Int, Int)


class Device(c.Structure):
    _fields_ = [(name, String) for name in ("name", "vendor", "model", "type")]


class Range(c.Structure):
    _fields_ = [(name, Int) for name in ("min", "max", "quant")]


class Option(c.Structure):
    _fields_ = ([(name, String) for name in ("name", "title", "desc")]
                + [(name, Int) for name in ("type", "unit", "size", "cap", "constraint_type")]
                + [("constraint", Ptr(Range))])


class Parameters(c.Structure):
    _fields_ = [(name, Int) for name in ("format", "last_frame", "stride", "width", "height", "depth")]


class HolderNotReady(ValueError):
    """The holder sensor could not confirm a load. Reading it again sends no movement command."""


class HolderBusy(HolderNotReady):
    """The device is still processing the insertion."""


FIRMWARE = BACKEND.parent / "DS_Elite5400.BIN"
FIRMWARE_SHA256 = "cbb19541b71846fb0504ad18ab449808f72af1eb1c7291bd9010a422071d23fe"


def firmware_payload():
    image = FIRMWARE.read_bytes()
    if hashlib.sha256(image).hexdigest() != FIRMWARE_SHA256:
        raise ValueError(f"The original Minolta FS-V4 firmware failed its integrity check: {FIRMWARE}")
    return image + sum(image).to_bytes(4, "little")


def backend():
    if not BACKEND.is_file():
        raise ValueError("The Minolta driver is missing. Rebuild it with Driver/build.sh.")
    lib = c.CDLL(str(BACKEND))
    devices = Ptr(Ptr(Device))
    signatures = {
        "sane_init": (Int, [Ptr(Int), Handle]),
        "sane_get_devices": (Int, [Ptr(devices), Int]),
        "sane_avision_minolta_startup_status": (Int, [String, Ptr(c.c_char), Ptr(Int), Ptr(Int)]),
        "sane_avision_minolta_load_firmware": (Int, [String, c.c_void_p, c.c_size_t]),
        "sane_open": (Int, [String, Ptr(Handle)]),
        "sane_get_option_descriptor": (Ptr(Option), [Handle, Int]),
        "sane_control_option": (Int, [Handle, Int, Int, Handle, Ptr(Int)]),
        "sane_start": (Int, [Handle]),
        "sane_get_parameters": (Int, [Handle, Ptr(Parameters)]),
        "sane_read": (Int, [Handle, Handle, Int, Ptr(Int)]),
        "sane_close": (None, [Handle]),
        "sane_exit": (None, []),
        "sane_strstatus": (String, [Int]),
    }
    for name, (result, args) in signatures.items():
        try:
            fn = getattr(lib, name)
        except AttributeError as error:
            raise ValueError("The installed Minolta driver is out of date. Rebuild it with Driver/build.sh.") from error
        fn.restype, fn.argtypes = result, args
    return lib


def check(lib, status, action):
    if status:
        reason = lib.sane_strstatus(status).decode(errors="replace").rstrip(".")
        hint = ""
        if status == 6:
            hint = " The driver reported a transport error. If you hear repeated grinding, switch the scanner off."
        raise ValueError(f"{action} failed ({reason}).{hint}")


def scanner_on_usb():
    """Read macOS's USB registry without opening the scanner or moving the holder."""
    try:
        inventory = subprocess.check_output(
            ["/usr/sbin/ioreg", "-r", "-c", "IOUSBHostDevice", "-d", "1", "-l", "-w", "0"],
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("macOS could not read the USB device list.") from error
    for device in inventory.split(b"+-o "):
        ids = dict(re.findall(rb'^\s*"(idVendor|idProduct)"\s*=\s*(\d+)\s*$', device, re.M))
        if ids and int(ids.get(b"idVendor", 0)) == 0x0686 and int(ids.get(b"idProduct", 0)) == 0x400e:
            return True
    return False


def startup_status(lib, name):
    revision = c.create_string_buffer(5)
    requested, holder = Int(), Int()
    status = lib.sane_avision_minolta_startup_status(name, revision, c.byref(requested), c.byref(holder))
    check(lib, status, "Checking scanner startup and holder status")
    if requested.value not in (0, 1):
        raise ValueError("The scanner reported an unknown firmware status.")
    if holder.value not in (2, 3, 0xff):
        raise ValueError("The scanner could not identify the holder.")
    return revision.value, requested.value, holder.value != 0xff


@contextmanager
def open_scanner():
    lib = backend()
    check(lib, lib.sane_init(None, None), "Driver initialization")
    try:
        devices = Ptr(Ptr(Device))()
        check(lib, lib.sane_get_devices(c.byref(devices), 1), "USB discovery")
        names = []
        for device in devices:
            if not device:
                break
            info = device.contents
            if (info.vendor.lower(), info.model.lower()) == (b"minolta", b"dimage scan elite 5400"):
                names.append(info.name)
        if not names:
            raise ValueError("The Minolta 5400 is unavailable. Check power and USB, and close other scanning apps.")
        if len(names) != 1:
            raise ValueError("More than one Elite 5400 is connected. Connect the scanner you want to use.")
        name = names[0]
        revision, requested, loaded = startup_status(lib, name)
        if requested == 1 and revision != b"1.10":
            if revision != b"1.07":
                raise ValueError(f"No matching Minolta startup firmware for revision {revision!r}.")
            if loaded:
                raise ValueError("The scanner requests startup firmware. When quiet, eject the holder "
                                 "with its front button and reopen CrazyDimageScanElite5400 with the holder out.")
            payload = firmware_payload()
            print("Starting the FS-V4 with Minolta firmware. Keep the holder out.", flush=True)
            result = lib.sane_avision_minolta_load_firmware(name, payload, len(payload))
            check(lib, result, "Minolta firmware startup")
            revision, requested, loaded = startup_status(lib, name)
            if revision != b"1.10" and (revision != b"1.07" or requested):
                raise ValueError("The scanner did not confirm startup. Leave the holder out and restart CrazyDimageScanElite5400.")
        handle = Handle()
        status = lib.sane_open(names[0], c.byref(handle))
        if loaded and status == 3:
            raise ValueError("The scanner could not confirm a ready frame and calibration with the holder "
                             "loaded. When quiet, eject it with the front button, then restart with it out.")
        check(lib, status, "Scanner initialization")
        try:
            yield Scanner(lib, handle, loaded)
        finally:
            lib.sane_close(handle)
    finally:
        lib.sane_exit()


class Scanner:
    def __init__(self, lib, handle, loaded_at_open=False):
        self.lib, self.handle = lib, handle
        self.loaded_at_open = loaded_at_open

    def option(self, name, *, optional=False):
        index = 0
        while True:
            desc = self.lib.sane_get_option_descriptor(self.handle, index)
            if not desc:
                if optional:
                    return None
                raise ValueError(f"The driver does not provide the {name} option.")
            if desc.contents.name == name.encode():
                if desc.contents.cap & 32:  # SANE_CAP_INACTIVE
                    if optional:
                        return None
                    raise ValueError(f"The driver reports that {name} is unavailable.")
                return index, desc.contents
            index += 1

    def holder_capacity(self):
        index, _ = self.option("frame")
        # Avision refreshes the physical holder and its range only when frame is read.
        status = self.lib.sane_control_option(self.handle, index, 0, c.byref(Int()), None)
        if status == 3:  # SANE_STATUS_DEVICE_BUSY
            raise HolderBusy("The scanner is busy sensing the holder.")
        if status == 6:  # Avision maps several vendor-specific medium errors to SANE_STATUS_JAMMED.
            raise HolderNotReady("The scanner reported a holder transport error and could not confirm the load.")
        check(self.lib, status, "Reading the film holder")
        _, desc = self.option("frame")
        if desc.constraint_type != 1 or not desc.constraint:
            raise ValueError("The driver did not report the film holder's slot range.")
        capacity = desc.constraint.contents.max
        if capacity not in (1, 4, 6):
            raise ValueError(f"The scanner reported an unexpected holder capacity ({capacity}).")
        return capacity

    def eject(self):
        index, desc = self.option("eject-holder")
        if desc.type != 4 or not desc.cap & 1:  # SANE_TYPE_BUTTON and SANE_CAP_SOFT_SELECT
            raise ValueError("The driver does not expose a holder eject button.")
        status = self.lib.sane_control_option(self.handle, index, 1, None, None)
        if status == 3:
            raise ValueError("The scanner could not confirm holder release before the timeout.")
        check(self.lib, status, "Holder ejection")

    def set_option(self, name, value, *, optional=False):
        option = self.option(name, optional=optional)
        if option is None:
            return False
        index, desc = option
        if isinstance(value, str) and desc.type == 3:
            data = c.create_string_buffer(value.encode(), desc.size)
        elif isinstance(value, int) and desc.type in (0, 1, 2):
            data = Int(value)
        else:
            raise ValueError(f"Unexpected driver option type for {name}.")
        info = Int()
        status = self.lib.sane_control_option(self.handle, index, 1, c.byref(data), c.byref(info))
        action = f"Selecting and confirming holder slot {value}" if name == "frame" else f"Setting {name} to {value}"
        check(self.lib, status, action)
        if info.value & 1:
            raise ValueError(f"The driver could not set {name} to exactly {value}.")
        return True

    def autofocus(self, progress=None):
        """Measure the center of this frame in one FS-V4 optical focus sweep."""
        try:
            sweep = self.lib.sane_avision_minolta_autofocus
        except AttributeError as error:
            raise ValueError("The installed Minolta driver needs rebuilding for native autofocus.") from error
        sweep.restype = Int
        sweep.argtypes = [Handle, Ptr(Int), Ptr(Int), FocusProgress]
        position, confident = Int(), Int()
        def report(done, total):
            if done == total:
                progress("Applying focus", 0, 0)
            else:
                progress("Focus sweep", done, total)
        if progress:
            progress("Focus sweep", 0, 0)
        callback = FocusProgress(report) if progress else FocusProgress()
        status = sweep(self.handle, c.byref(position), c.byref(confident), callback)
        check(self.lib, status, "Native autofocus")
        return position.value if confident.value else None

    def read_capture(self, raw, progress=None):
        check(self.lib, self.lib.sane_start(self.handle), "Starting capture")
        params = Parameters()
        check(self.lib, self.lib.sane_get_parameters(self.handle, c.byref(params)), "Reading image dimensions")
        order = "le" if sys.byteorder == "little" else "be"
        formats = {(0, 8): "gray", (1, 8): "rgb24", (0, 16): "gray16" + order, (1, 16): "rgb48" + order}
        fmt = formats.get((params.format, params.depth))
        channels = 3 if params.format == 1 else 1
        if not fmt or params.width <= 0 or params.stride != params.width * channels * params.depth // 8:
            raise ValueError("The driver returned an unsupported image layout.")
        chunk = c.create_string_buffer(128 * 1024)
        view = memoryview(chunk).cast("B")
        length = Int()
        expected = params.stride * params.height if params.height > 0 else 0
        while True:
            status = self.lib.sane_read(self.handle, chunk, len(chunk), c.byref(length))
            if status == 5:  # SANE_STATUS_EOF
                break
            check(self.lib, status, "Reading scan data")
            raw.write(view[:length.value])
            if progress:
                progress("Reading", raw.tell(), expected)
        height, tail = divmod(raw.tell(), params.stride)
        if tail or not height or (params.height != -1 and height != params.height):
            raise ValueError(f"Incomplete image. Received {height} full lines, expected {params.height}.")
        return fmt, params.width, height

    def capture(self, target, dpi, ffmpeg, rotation=0, progress=None):
        with tempfile.TemporaryFile(dir=target.parent) as raw:
            fmt, width, height = self.read_capture(raw, progress)
            if progress:
                progress("Writing TIFF", 0, 0)
            raw.seek(0)
            subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-f", "rawvideo",
                            "-pixel_format", fmt, "-video_size", f"{width}x{height}", "-i", "pipe:0",
                            "-vf", ROTATION_FILTERS[rotation], "-frames:v", "1", "-pix_fmt", fmt,
                            "-dpi", str(dpi), "-compression_algo", "deflate" if dpi == 675 else "raw",
                            "-update", "1", str(target)], stdin=raw, check=True)

