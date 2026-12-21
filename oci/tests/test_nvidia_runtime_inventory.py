import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "remote"))

import oci_accelerators as accelerators  # noqa: E402
import oci_instance_reconcile as reconcile  # noqa: E402
import oci_nvidia_refresh as refresh  # noqa: E402

DYNAMIC = {'devices': [{'kind': 'nvidia-runtime', 'runtime_mode': 'dynamic'}]}
LIVE = {'gpus': ['GPU-1, 00000000:01:00.0, 580.1'], 'devices': ['/dev/nvidia0']}


class RuntimeInventory(unittest.TestCase):
    def test_a_dynamic_baseline_without_the_inventory_uses_the_live_host(self):
        with patch.object(accelerators.nvidia, 'snapshot', return_value=LIVE), \
             patch.object(accelerators.drm, 'verify'):
            accelerators.verify_baseline({}, DYNAMIC)

    def test_a_dynamic_baseline_still_refuses_another_gpu(self):
        recorded = {accelerators.nvidia.KEY: {'gpus': ['GPU-2, 00000000:02:00.0, 580.1'], 'devices': []}}
        with patch.object(accelerators.nvidia, 'snapshot', return_value=LIVE), \
             patch.object(accelerators.drm, 'verify'), \
             self.assertRaises(ValueError):
            accelerators.verify_baseline(recorded, DYNAMIC)

    def test_the_adoption_proposal_keeps_the_nvidia_inventory(self):
        # The proposal observes with the same capture as instances.observe,
        # which records the NVIDIA runtime next to the DRM devices.
        self.assertIs(reconcile.accelerators.capture, accelerators.capture)
        source = (ROOT / 'remote' / 'oci_instance_reconcile.py').read_text()
        self.assertIn("['gpu_devices'] = accelerators.capture(config)", source)
        self.assertNotIn('gpu_devices.capture(config)', source)

    def test_a_refresh_of_an_old_record_reads_the_live_host(self):
        record = {'observed': {'gpu_devices': {}}}
        with patch.object(refresh.nv, 'snapshot', return_value=LIVE):
            self.assertEqual(refresh.recorded_inventory(record), LIVE)
        record = {'observed': {'gpu_devices': {refresh.nv.KEY: {'gpus': [], 'devices': []}}}}
        self.assertEqual(refresh.recorded_inventory(record), {'gpus': [], 'devices': []})


if __name__ == '__main__':
    unittest.main()
