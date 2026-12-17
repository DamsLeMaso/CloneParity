import tempfile
import unittest
from pathlib import Path
from cloneparity.batch_budget import _cpu_quota, _linux_limits, host_capacity, plan_workers, MIB


class BudgetTests(unittest.TestCase):
    def test_cpu_quota(self):
        self.assertEqual(_cpu_quota('200000 100000'), 2)
        self.assertEqual(_cpu_quota('50000 100000'), 1)
        self.assertIsNone(_cpu_quota('max 100000'))
        for invalid in ('0 100000', '1000 0', 'max -1', 'garbage'):
            with self.assertRaises(ValueError):
                _cpu_quota(invalid)

    def test_all_limits_and_unknown_disk(self):
        cap = dict(cpus=8, memory_mib=1500, disk_mib=10000, observed=[])
        result = plan_workers(10, 512, 2048, 1024, 4096, cap)
        self.assertEqual(result['jobs'], 2)
        self.assertEqual(result['limiting_factors'], ['memory'])
        self.assertFalse(result['enforced_resource_limits'])
        self.assertEqual(plan_workers(10, 512, 2048, 1024, 4096, dict(cap, disk_mib=None))['jobs'], 0)
        self.assertEqual(plan_workers(10, 512, 2048, 1024, 4096, dict(cap, memory_mib=511))['jobs'], 0)
        self.assertEqual(plan_workers(1, 512, 2048, 1024, 4096, cap)['jobs'], 1)
        self.assertEqual(plan_workers(10, 512, 2048, 1024, 4096, dict(cap, memory_mib=None))['jobs'], 4)

    def test_nested_cgroup_caps_and_host_headroom(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mount = root / 'mount'
            leaf = mount / 'parent' / 'leaf'
            leaf.mkdir(parents=True)
            cg = root / 'cgroup'
            cg.write_text('0::/parent/leaf\n')
            mem = root / 'meminfo'
            mem.write_text('MemAvailable: 8192000 kB\n')
            (leaf / 'cpu.max').write_text('max 100000')
            (leaf.parent / 'cpu.max').write_text('200000 100000')
            (mount / 'cpu.max').write_text('400000 100000')
            (leaf / 'memory.max').write_text('max')
            (leaf / 'memory.current').write_text('0')
            (leaf.parent / 'memory.max').write_text(str(2048 * MIB))
            (leaf.parent / 'memory.current').write_text(str(1536 * MIB))
            cpus, memory, observed = _linux_limits(cg, mount, mem)
            self.assertEqual(min(cpus), 2)
            self.assertEqual(min(memory), 512 * MIB)
            self.assertIn('cgroup_v2_memory_headroom', observed)
            cg.write_text('0::/../../outside\n')
            self.assertEqual(_linux_limits(cg, mount, mem)[0], [])

    def test_real_capacity_and_invalid_inputs(self):
        capacity = host_capacity()
        self.assertGreaterEqual(capacity['cpus'], 1)
        for bad in (0, -1, True, 1048577):
            with self.assertRaises(ValueError):
                plan_workers(10, bad, 2048, 1024, 4096, capacity)
