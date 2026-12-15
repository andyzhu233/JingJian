"""Read the Windows performance counters via DXGI + PDH, without installing drivers."""

import ctypes as c
import math
import sys
import threading
from uuid import UUID


class Desc(c.Structure):
    _fields_ = [
        ("name", c.c_wchar * 128),
        ("vendor", c.c_uint32),
        ("device", c.c_uint32),
        ("subsys", c.c_uint32),
        ("revision", c.c_uint32),
        ("vram", c.c_size_t),
        ("system", c.c_size_t),
        ("shared", c.c_size_t),
        ("lo", c.c_uint32),
        ("hi", c.c_uint32),
    ]


P = c.c_void_p


def com(obj, i, *types):
    addr = c.cast(obj, c.POINTER(c.POINTER(P)))[0][i]
    return c.WINFUNCTYPE(c.c_long, P, *types)(addr)


def adapters():
    """Resolve NVIDIA adapter LUIDs using IDXGIFactory and IDXGIAdapter::GetDesc."""
    factory = P()
    iid = (c.c_ubyte * 16).from_buffer_copy(UUID("7b7166ec-21c7-44ae-b21a-c9ae321ae369").bytes_le)
    dxgi = c.WinDLL("dxgi.dll", winmode=0x800)
    if dxgi.CreateDXGIFactory(c.byref(iid), c.byref(factory)):
        return []
    out = []
    try:
        for i in range(16):
            dev = P()
            if com(factory, 7, c.c_uint32, c.POINTER(P))(factory, i, c.byref(dev)):
                break
            try:
                d = Desc()
                if not com(dev, 8, c.POINTER(Desc))(dev, c.byref(d)) and d.vendor == 0x10DE:
                    out.append((d.name, d.vram // (1024**2), f"luid_0x{d.hi:08X}_0x{d.lo:08X}_phys_0"))
            finally:
                com(dev, 2)(dev)
    finally:
        com(factory, 2)(factory)
    return out


class Reading(c.Structure):
    _fields_ = [("status", c.c_uint32), ("value", c.c_double)]


FIELDS = ("dedicated_mib", "shared_mib", "available_mib", "pages_input_s", "pages_output_s", "pagefile_pct")


class Peaks:
    def __init__(self):
        self.values = dict.fromkeys(FIELDS)

    def add(self, row):
        for key, value in row.items():
            if value is None or not math.isfinite(value) or value < 0:
                continue
            combine = min if key == "available_mib" else max
            old = self.values.get(key)
            self.values[key] = combine(old, value) if old is not None else value

    def snapshot(self):
        return {k: round(v, 2) if v is not None else None for k, v in self.values.items()}


class Sampler:
    """Sample the first reporting NVIDIA adapter and system counters, not only one process."""

    def __init__(self):
        self.api = None
        self.query = P()
        self.series = {}
        self.gpus = []
        self.gpu = None
        self.stop = threading.Event()
        self.guard = threading.Lock()
        self.window = Peaks()
        self.overall = Peaks()
        self.worker = None
        self.samples = 0

    def _counter(self, path):
        handle = P()
        if self.api.PdhAddEnglishCounterW(self.query, path, None, c.byref(handle)) != 0:
            return None
        return handle

    def _value(self, handle):
        if not handle:
            return None
        entry = Reading()
        if self.api.PdhGetFormattedCounterValue(handle, 0x200, None, c.byref(entry)):
            return None
        return entry.value if entry.status in (0, 1) else None

    def _read(self):
        with self.guard:
            if not self.query or self.api.PdhCollectQueryData(self.query):
                return
            values = {k: self._value(ch) for k, ch in self.series.items()}
            for name, dedicated, shared in self.gpus:
                vram = self._value(dedicated)
                if vram is None:
                    continue
                self.gpu = name
                values["dedicated_mib"] = vram / (1024**2)
                ram = self._value(shared)
                values["shared_mib"] = None if ram is None else ram / (1024**2)
                break
            self.samples += 1
            self.window.add(values)
            self.overall.add(values)

    def _monitor(self):
        while not self.stop.wait(0.5):
            self._read()

    def reset(self):
        with self.guard:
            self.window = Peaks()

    def snapshot(self):
        # Keep rate counters on the fixed monitor cadence, even for very short jobs.
        with self.guard:
            return self.window.snapshot()

    def summary(self):
        with self.guard:
            return {"gpu": self.gpu, "samples": self.samples, "interval_s": 0.5, **self.overall.snapshot()}

    def __enter__(self):
        if sys.platform != "win32":
            return self
        try:
            self.api = c.WinDLL("pdh.dll", winmode=0x800)
            if self.api.PdhOpenQueryW(None, None, c.byref(self.query)):
                return self
            self.series = {
                "available_mib": self._counter(r"\Memory\Available MBytes"),
                "pages_input_s": self._counter(r"\Memory\Pages Input/sec"),
                "pages_output_s": self._counter(r"\Memory\Pages Output/sec"),
                "pagefile_pct": self._counter(r"\Paging File(_Total)\% Usage"),
            }
            for name, _, luid in adapters():
                base = rf"\GPU Adapter Memory({luid})"
                self.gpus.append(
                    (
                        name,
                        self._counter(base + r"\Dedicated Usage"),
                        self._counter(base + r"\Shared Usage"),
                    )
                )
            self._read()
            self.worker = threading.Thread(target=self._monitor, name="jj-pdh", daemon=True)
            self.worker.start()
        except (AttributeError, OSError):
            self.__exit__(None, None, None)
        return self

    def __exit__(self, *_):
        self.stop.set()
        if self.worker:
            self.worker.join()
        if self.query:
            self.api.PdhCloseQuery(self.query)
            self.query = P()
