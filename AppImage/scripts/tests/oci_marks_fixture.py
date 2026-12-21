"""Marks of OCI operations as the engine writes them, read by the engine's
own reader from the repository."""
import json
from pathlib import Path
import time
from unittest import mock

ENGINE = Path(__file__).resolve().parents[3] / "oci" / "remote" / "oci_operation_notice.py"
PID, START = 4242, 987654


def stat_line(pid, start):
    return f"{pid} (oci update) S " + " ".join(str(field) for field in range(1, 19)) + f" {start} 0 0\n"


class Marks:
    """Points the Monitor at the engine of the repository, with a fake /proc."""

    def __init__(self, case, markers, instances=None):
        import oci_operations
        self.markers = Path(markers)
        self.markers.mkdir(parents=True, exist_ok=True)
        self.proc = self.markers.parent / (self.markers.name + "-proc")
        self.proc.mkdir(exist_ok=True)
        patches = [("ENGINE", str(ENGINE)), ("MARKERS", str(self.markers))]
        if instances is not None:
            patches.append(("INSTANCES", str(instances)))
        for name, value in patches:
            patcher = mock.patch.object(oci_operations, name, value)
            patcher.start()
            case.addCleanup(patcher.stop)
        patcher = mock.patch.object(oci_operations._engine(), "PROC", self.proc)
        patcher.start()
        case.addCleanup(patcher.stop)

    def write(self, vmid, started=None, ended=None, running=True):
        """A mark of an operation whose process runs, or was killed."""
        started = time.time() if started is None else started
        folder = self.proc / str(PID)
        if running:
            folder.mkdir(exist_ok=True)
            (folder / "stat").write_text(stat_line(PID, START))
        elif folder.exists():
            (folder / "stat").unlink()
            folder.rmdir()
        (self.markers / str(vmid)).write_text(json.dumps(
            {"started": started, "ended": ended, "process": {"pid": PID, "start": START}}))
