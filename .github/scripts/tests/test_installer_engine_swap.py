"""An update of ProxMenux replaces the OCI engine between OCI operations: the
new engine is staged and renamed into place while the instance registry lock
is held, after an operation still in progress has ended."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
INSTALLERS = ("install_proxmenux.sh", "install_proxmenux_beta.sh")


def functions(name):
    text = (ROOT / name).read_text()
    found = re.search(r"\nreplace_oci_engine\(\) \{\n.*?\n\}\n\nswap_oci_engine\(\) \{\n.*?\n\}\n", text, re.S)
    return found.group(0).replace("flock -E 75 -w 60 9", "flock -E 75 -w 1 9")


@unittest.skipUnless(shutil.which("flock"), "flock is not installed")
class EngineSwap(unittest.TestCase):
    def run_installer(self, name, folder, held=False):
        base = Path(folder) / "base"
        (base / "oci" / "engine" / "remote").mkdir(parents=True)
        (base / "oci" / "engine" / "remote" / "old.py").write_text("old")
        (base / "oci" / "instances").mkdir()
        source = Path(folder) / "clone" / "oci" / "remote"
        source.mkdir(parents=True)
        (source / "new.sh").write_text("new")
        script = Path(folder) / "run.sh"
        script.write_text('BASE_DIR="$1"\nTAB=""\nmsg_warn() { echo "WARN $1"; }\n' + functions(name)
                          + 'replace_oci_engine && echo replaced\n')
        holder = None
        if held:
            holder = subprocess.Popen(["flock", str(base / "oci" / "instances" / ".lock"), "sleep", "3"])
            for _ in range(50):
                if subprocess.run(["flock", "-n", str(base / "oci" / "instances" / ".lock"), "true"]).returncode:
                    break
                subprocess.run(["sleep", "0.1"])
        try:
            result = subprocess.run(["bash", str(script), str(base)], cwd=Path(folder) / "clone",
                                    capture_output=True, text=True, timeout=60)
        finally:
            if holder:
                holder.kill()
                holder.wait()
        return base, result

    def test_the_engine_is_replaced_when_no_operation_runs(self):
        for name in INSTALLERS:
            with tempfile.TemporaryDirectory() as folder:
                base, result = self.run_installer(name, folder)
                self.assertIn("replaced", result.stdout, name)
                engine = base / "oci" / "engine"
                self.assertTrue((engine / "remote" / "new.sh").is_file(), name)
                self.assertTrue(os.access(engine / "remote" / "new.sh", os.X_OK), name)
                self.assertFalse((engine / "remote" / "old.py").exists(), name)
                self.assertFalse((base / "oci" / "engine.new").exists(), name)
                self.assertFalse((base / "oci" / "engine.old").exists(), name)

    def test_an_operation_in_progress_is_waited_for_however_long_it_takes(self):
        for name in INSTALLERS:
            with tempfile.TemporaryDirectory() as folder:
                base, result = self.run_installer(name, folder, held=True)
                self.assertIn("Still waiting for the OCI operation", result.stdout, name)
                self.assertIn("replaced", result.stdout, name)
                engine = base / "oci" / "engine"
                self.assertTrue((engine / "remote" / "new.sh").is_file(), name)
                self.assertFalse((engine / "remote" / "old.py").exists(), name)
                self.assertFalse((base / "oci" / "engine.new").exists(), name)


class EngineSwapWiring(unittest.TestCase):
    def test_the_catalog_reset_and_hook_refresh_follow_a_replaced_engine(self):
        for name in INSTALLERS:
            text = (ROOT / name).read_text()
            self.assertIn('if [ -d "./oci" ] && replace_oci_engine; then', text, name)
            self.assertNotIn('rm -rf "$BASE_DIR/oci/engine"\n', text, name)


if __name__ == "__main__":
    unittest.main()
