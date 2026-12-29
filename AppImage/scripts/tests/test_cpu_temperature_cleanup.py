"""The periodic cleanup closes old CPU usage warnings, never the temperature
one: its own check closes it once the readings are cool."""
import io
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from health_fixture_modules import load_health_persistence


class CpuTemperatureCleanupTests(unittest.TestCase):
    def test_only_the_usage_warning_is_closed_when_the_cpu_is_idle(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        module = load_health_persistence(tmp.name)
        store = module.health_persistence
        store.record_error('cpu_temperature', 'temperature', 'WARNING', 'CPU at 85°C', {})
        store.record_error('cpu_usage', 'cpu', 'WARNING', 'CPU at 96%', {})
        conn = store._get_conn()
        conn.execute('UPDATE errors SET last_seen = ?', ((datetime.now() - timedelta(minutes=6)).isoformat(),))
        conn.commit()
        conn.close()
        vital_signs = ModuleType('vital_signs')
        vital_signs.MEMORY_INTERVAL = 10
        vital_signs.cpu = lambda: {'value': 20}
        vital_signs.memory = lambda max_age: (SimpleNamespace(percent=30), 0)
        with patch('builtins.print'), \
                patch('subprocess.run', side_effect=OSError('no host tools in the test')), \
                patch.dict(sys.modules, {'vital_signs': vital_signs}), \
                patch.object(module, 'open', side_effect=lambda *args, **kwargs: io.StringIO('4000.0 1.0\n'), create=True):
            store.cleanup_old_errors()
        conn = store._get_conn()
        active = {row[0] for row in conn.execute('SELECT error_key FROM errors WHERE resolved_at IS NULL')}
        conn.close()
        self.assertEqual(active, {'cpu_temperature'})


if __name__ == '__main__':
    unittest.main()
