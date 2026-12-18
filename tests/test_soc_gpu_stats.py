"""Live data of SoC GPUs from sysfs, debugfs and the DRM clients in procfs.

The trees copy the layout of a Raspberry Pi CM5 (V3D with gpu_stats, its
clock in debugfs, the cpu-thermal zone) and of a Rockchip board (Mali with
devfreq and a gpu-thermal zone).
"""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AppImage/scripts"))
import soc_gpu_stats

V3D = {"slot": "platform:1002000000.v3d", "pci_driver": "v3d",
       "drm_nodes": ["/dev/dri/card0", "/dev/dri/renderD128"]}
MALI = {"slot": "platform:fb000000.gpu", "pci_driver": "panthor",
        "drm_nodes": ["/dev/dri/card1", "/dev/dri/renderD128"]}

CLK_SUMMARY = """\
                                 enable  prepare  protect                                duty  hardware                            connection
   clock                          count    count    count        rate   accuracy phase  cycle    enable   consumer                         id
---------------------------------------------------------------------------------------------------------------------------------------------
 fw-clk-arm                          0       0        0        1500000000  0          0     50000      Y   cpu0                            no_connection_id
                                                                                                           cpu1                            no_connection_id
 fw-clk-v3d                          0       0        0        500000000   0          0     50000      Y   1002000000.v3d                  no_connection_id
"""


def gpu_stats(stamp, **runtimes):
    lines = ["queue\ttimestamp\tjobs\truntime"]
    for queue in ("bin", "render", "tfu", "csd", "cache_clean", "cpu"):
        lines.append(f"{queue}\t{stamp}\t0\t{runtimes.get(queue, 0)}")
    return "\n".join(lines) + "\n"


class FakeClock:
    """monotonic_ns that only moves on sleep, which can also change files."""

    def __init__(self):
        self.now = 10 ** 12
        self.sleeps = []
        self.on_sleep = None

    def monotonic_ns(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += int(seconds * 1e9)
        if self.on_sleep:
            self.on_sleep()

    def advance(self, seconds):
        self.now += int(seconds * 1e9)


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.sys = self.root / "sys"
        self.proc = self.root / "proc"
        self.debugfs = self.root / "debug"
        for path in (self.sys / "class/drm", self.proc, self.debugfs):
            path.mkdir(parents=True)
        self.clock = FakeClock()
        clock_patch = patch.object(soc_gpu_stats, "time", self.clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        soc_gpu_stats._samples.clear()
        soc_gpu_stats._clock_names.clear()

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def device(self, relative, nodes):
        device = self.sys / "devices" / relative
        device.mkdir(parents=True)
        for name, number in nodes.items():
            drm = self.sys / "class/drm" / name
            drm.mkdir()
            os.symlink(device, drm / "device")
            (drm / "dev").write_text(number + "\n")
        return device

    def zone(self, number, zone_type, millidegrees):
        self.write(f"sys/class/thermal/thermal_zone{number}/type", zone_type + "\n")
        self.write(f"sys/class/thermal/thermal_zone{number}/temp", f"{millidegrees}\n")

    def client(self, pid, fd, target, comm, fdinfo):
        fd_dir = self.proc / str(pid) / "fd"
        fd_dir.mkdir(parents=True, exist_ok=True)
        os.symlink(target, fd_dir / str(fd))
        self.write(f"proc/{pid}/fdinfo/{fd}", fdinfo)
        self.write(f"proc/{pid}/comm", comm + "\n")

    def realtime(self, gpu):
        return soc_gpu_stats.realtime(gpu, str(self.sys), str(self.proc), str(self.debugfs))

    def pi(self):
        device = self.device("platform/axi/1002000000.v3d", {"card0": "226:0", "renderD128": "226:128"})
        (device / "gpu_stats").write_text(gpu_stats(1_000_000_000))
        self.write("debug/clk/clk_summary", CLK_SUMMARY)
        self.write("debug/clk/fw-clk-v3d/clk_rate", "500000000\n")
        self.write("debug/clk/fw-clk-v3d/clk_max_rate", "960000000\n")
        self.write("debug/dri/128/bo_stats", "allocated bos:          3\nallocated bo size (kb): 2048\n")
        self.zone(0, "cpu-thermal", 51250)
        return device


    def mali(self, load=None):
        device = self.device("platform/fb000000.gpu", {"card1": "226:1", "renderD128": "226:128"})
        devfreq = self.sys / "class/devfreq/fb000000.gpu"
        devfreq.mkdir(parents=True)
        os.symlink(device, devfreq / "device")
        (devfreq / "cur_freq").write_text("800000000\n")
        (devfreq / "max_freq").write_text("1000000000\n")
        if load is not None:
            (devfreq / "load").write_text(load)
        self.zone(0, "soc-thermal", 45000)
        self.zone(1, "gpu-thermal", 47500)
        return device


class V3dTests(Fixture):
    def test_queue_deltas_give_the_load_of_each_queue(self):
        device = self.pi()
        # 0.5 s between samples: render busy 250 ms, binning 100 ms, the
        # CPU queue the whole time
        self.clock.on_sleep = lambda: (device / "gpu_stats").write_text(
            gpu_stats(1_500_000_000, render=250_000_000, bin=100_000_000, cpu=500_000_000))
        data = self.realtime(V3D)
        engines = {engine["name"]: engine["utilization"] for engine in data["engines"]}
        self.assertEqual(engines["Render/3D"], 50.0)
        self.assertEqual(engines["Binning"], 20.0)
        # Jobs the CPU runs and cache cleaning get no bar and do not count
        self.assertNotIn("CPU jobs", engines)
        self.assertNotIn("Cache clean", engines)
        # The busiest GPU queue
        self.assertEqual(data["utilization_gpu"], 50.0)
        self.assertTrue(data["has_monitoring_tool"])

    def test_clock_temperature_and_memory_of_a_pi(self):
        self.pi()
        data = self.realtime(V3D)
        self.assertEqual(data["clock_graphics"], "500 MHz")
        self.assertEqual(data["clock_graphics_max"], "960 MHz")
        self.assertEqual((data["temperature"], data["temperature_source"]), (51.2, "soc"))
        # What the driver has allocated
        self.assertEqual(data["shared_memory_used"], "2.0 MB")
        self.assertEqual(data["processes"], [])
        self.assertNotIn("memory_total", data)

    def test_the_driver_allocation_wins_over_the_clients(self):
        self.pi()
        self.client(100, 5, "/dev/dri/renderD128", "selkies",
                    "drm-driver:\tv3d\ndrm-client-id:\t17\ndrm-engine-render:\t0 ns\n"
                    "drm-total-memory:\t8192 KiB\ndrm-shared-memory:\t4096 KiB\ndrm-resident-memory:\t8192 KiB\n")
        data = self.realtime(V3D)
        self.assertEqual(data["shared_memory_used"], "2.0 MB")
        self.assertEqual(data["processes"][0]["memory"]["resident"], 8 * 1024 ** 2)

    def test_the_first_call_takes_a_second_sample_and_later_calls_reuse_the_last(self):
        device = self.pi()
        self.realtime(V3D)
        self.assertEqual(self.clock.sleeps, [soc_gpu_stats.FIRST_SAMPLE_GAP])
        self.clock.advance(4)
        (device / "gpu_stats").write_text(gpu_stats(5_000_000_000, csd=1_000_000_000))
        data = self.realtime(V3D)
        self.assertEqual(self.clock.sleeps, [soc_gpu_stats.FIRST_SAMPLE_GAP])
        self.assertEqual(data["utilization_gpu"], 25.0)

    def test_a_stale_previous_sample_is_not_used(self):
        self.pi()
        self.realtime(V3D)
        self.clock.advance(soc_gpu_stats.MAX_SAMPLE_AGE + 1)
        self.realtime(V3D)
        self.assertEqual(len(self.clock.sleeps), 2)

    def test_counters_that_go_back_give_no_load(self):
        device = self.pi()
        (device / "gpu_stats").write_text(gpu_stats(1_000_000_000, render=900))
        self.clock.on_sleep = lambda: (device / "gpu_stats").write_text(gpu_stats(1_500_000_000, render=10))
        engines = {engine["name"] for engine in self.realtime(V3D)["engines"]}
        self.assertNotIn("Render/3D", engines)


class DevfreqTests(Fixture):
    def test_devfreq_gives_load_and_clock(self):
        self.mali(load="37@800000000Hz\n")
        data = self.realtime(MALI)
        self.assertEqual(data["utilization_gpu"], 37.0)
        self.assertEqual(data["clock_graphics"], "800 MHz")
        self.assertEqual(data["clock_graphics_max"], "1000 MHz")
        # A zone of its own wins over the SoC one
        self.assertEqual((data["temperature"], data["temperature_source"]), (47.5, "gpu"))

    def test_without_load_no_idle_value_until_the_driver_reports_engine_time(self):
        self.mali()
        data = self.realtime(MALI)
        self.assertNotIn("utilization_gpu", data)
        self.assertNotIn("shared_memory_used", data)
        self.assertTrue(data["has_monitoring_tool"])

    def test_display_controllers_show_no_clock_of_their_own(self):
        self.pi()
        (self.sys / "class/drm/card0-DSI-1").mkdir()
        self.assertNotIn("clock_graphics", self.realtime(V3D))


class ClientTests(Fixture):
    FDINFO = ("pos:\t0\nflags:\t02100002\ndrm-driver:\tpanthor\ndrm-client-id:\t{client}\n"
              "drm-engine-panthor:\t{busy} ns\ndrm-cycles-panthor:\t100\n"
              "drm-total-memory:\t2048 KiB\ndrm-resident-memory:\t1024 KiB\n")

    def setUp(self):
        super().setUp()
        self.mali()
        jellyfin = self.FDINFO.format(client=7, busy=0)
        self.client(100, 5, "/dev/dri/renderD128", "jellyfin", jellyfin)
        # The same client in a child process is counted once
        self.client(101, 3, "/dev/dri/renderD128", "ffmpeg", jellyfin)
        # Another driver and another node of the same driver are left out
        self.client(102, 4, "/dev/dri/renderD129", "other", self.FDINFO.format(client=8, busy=0))
        self.client(103, 4, "/dev/dri/card0", "v3d-user",
                    "drm-driver:\tv3d\ndrm-client-id:\t9\ndrm-engine-render:\t5 ns\n")
        self.client(104, 1, "/dev/null", "shell", "pos:\t0\n")

        def busy():
            self.write("proc/100/fdinfo/5", self.FDINFO.format(client=7, busy=100_000_000))
            self.write("proc/101/fdinfo/3", self.FDINFO.format(client=7, busy=100_000_000))
        self.clock.on_sleep = busy

    def test_processes_are_the_clients_of_this_device_once(self):
        data = self.realtime(MALI)
        self.assertEqual([(p["pid"], p["name"]) for p in data["processes"]], [(100, "jellyfin")])
        process = data["processes"][0]
        self.assertEqual(process["memory"], {"total": 2 * 1024 ** 2, "shared": 0, "resident": 1024 ** 2})
        # 100 ms busy in a 250 ms window
        self.assertEqual(process["engines"], {"Panthor": "40.0%"})
        self.assertEqual(data["shared_memory_used"], "1.0 MB")

    def test_buffers_shared_between_clients_are_counted_once(self):
        self.write("proc/100/fdinfo/5", self.FDINFO.format(client=7, busy=0)
                   + "drm-shared-memory:\t512 KiB\n")
        self.client(105, 6, "/dev/dri/renderD128", "kwin_wayland",
                    "drm-driver:\tpanthor\ndrm-client-id:\t10\ndrm-total-memory:\t3072 KiB\n"
                    "drm-shared-memory:\t2048 KiB\ndrm-resident-memory:\t3072 KiB\n")
        self.clock.on_sleep = None
        data = self.realtime(MALI)
        # 512 + 1024 KiB of their own, plus the largest shared set once
        self.assertEqual(data["shared_memory_used"], "3.5 MB")

    def test_client_engine_time_is_the_load_without_devfreq_load(self):
        data = self.realtime(MALI)
        self.assertEqual(data["utilization_gpu"], 40.0)
        self.assertEqual(data["engines"], [{"name": "Panthor", "utilization": 40.0}])

    def test_engine_capacity_divides_the_busy_time(self):
        fdinfo = ("drm-driver:\tpanthor\ndrm-client-id:\t7\n"
                  "drm-engine-render:\t{busy} ns\ndrm-engine-capacity-render:\t2\n")
        self.write("proc/100/fdinfo/5", fdinfo.format(busy=0))
        self.write("proc/101/fdinfo/3", fdinfo.format(busy=0))
        self.clock.on_sleep = lambda: self.write("proc/100/fdinfo/5", fdinfo.format(busy=100_000_000))
        data = self.realtime(MALI)
        self.assertEqual(data["processes"][0]["engines"], {"Render/3D": "20.0%"})
        self.assertNotIn("memory", data["processes"][0])


class DeviceNumberTests(Fixture):
    """Open DRM files matched by device number, as on a real host."""
    FDINFO = "drm-driver:\tmsm\ndrm-client-id:\t{client}\ndrm-engine-gpu:\t{busy} ns\n"
    ADRENO = {"slot": "platform:ae01000.display-controller", "pci_driver": "msm_dpu",
              "drm_nodes": ["/dev/dri/card0", "/dev/dri/renderD128"]}

    def setUp(self):
        super().setUp()
        self.device("platform/ae01000.display-controller", {"card0": "226:0", "renderD128": "226:128"})
        self.numbers = {}
        numbers = patch.object(soc_gpu_stats, "_device_number",
                               lambda fd_path: self.numbers.get(os.readlink(fd_path)))
        numbers.start()
        self.addCleanup(numbers.stop)

    def test_clients_are_matched_by_number_whatever_the_driver_name(self):
        self.numbers = {"/dev/dri/renderD128": "226:128", "/dev/dri/renderD129": "226:129"}
        self.client(100, 5, "/dev/dri/renderD128", "jellyfin", self.FDINFO.format(client=3, busy=0))
        self.client(101, 5, "/dev/dri/renderD129", "other", self.FDINFO.format(client=4, busy=0))
        self.clock.on_sleep = lambda: self.write("proc/100/fdinfo/5", self.FDINFO.format(client=3, busy=125_000_000))
        data = self.realtime(self.ADRENO)
        self.assertEqual([p["pid"] for p in data["processes"]], [100])
        self.assertEqual(data["utilization_gpu"], 50.0)

    def test_idle_only_once_engine_time_was_seen_and_every_file_was_matched(self):
        self.numbers = {"/dev/dri/renderD128": "226:128"}
        self.client(100, 5, "/dev/dri/renderD128", "jellyfin", self.FDINFO.format(client=3, busy=0))
        self.realtime(self.ADRENO)
        os.remove(self.proc / "100/fd/5")
        self.clock.advance(2)
        self.assertEqual(self.realtime(self.ADRENO)["utilization_gpu"], 0.0)
        # A DRM file that cannot be identified may be this GPU
        self.client(102, 4, "/dev/dri/renderD129", "unknown", self.FDINFO.format(client=9, busy=0))
        self.clock.advance(2)
        self.assertNotIn("utilization_gpu", self.realtime(self.ADRENO))

    def test_no_engine_time_while_profiling_is_off(self):
        self.numbers = {"/dev/dri/renderD128": "226:128"}
        (self.sys / "devices/platform/ae01000.display-controller/profiling").write_text("0\n")
        self.client(100, 5, "/dev/dri/renderD128", "jellyfin", self.FDINFO.format(client=3, busy=0))
        data = self.realtime(self.ADRENO)
        self.assertNotIn("utilization_gpu", data)
        self.assertEqual(data["engines"], [])
        self.assertEqual(data["processes"][0]["engines"], {})
        os.remove(self.proc / "100/fd/5")
        self.clock.advance(2)
        self.assertNotIn("utilization_gpu", self.realtime(self.ADRENO))


class MissingDataTests(Fixture):
    def test_a_gpu_without_its_drm_nodes_has_no_live_data(self):
        data = self.realtime(V3D)
        self.assertEqual(data, {"has_monitoring_tool": False, "processes": [], "engines": []})

    def test_nothing_readable_means_no_monitoring(self):
        self.device("platform/axi/1002000000.v3d", {"card0": "226:0", "renderD128": "226:128"})
        os.rmdir(self.proc)
        data = self.realtime(V3D)
        self.assertFalse(data["has_monitoring_tool"])
        for key in ("utilization_gpu", "clock_graphics", "temperature", "shared_memory_used"):
            self.assertNotIn(key, data)

    def test_a_clock_without_limit_has_no_maximum(self):
        self.pi()
        self.write("debug/clk/fw-clk-v3d/clk_max_rate", "18446744073709551615\n")
        data = self.realtime(V3D)
        self.assertEqual(data["clock_graphics"], "500 MHz")
        self.assertNotIn("clock_graphics_max", data)

    def test_the_acpi_zone_is_not_the_soc(self):
        self.zone(0, "acpitz", 30000)
        self.assertEqual(soc_gpu_stats.temperature(str(self.sys)), (None, None))


if __name__ == "__main__":
    unittest.main()
