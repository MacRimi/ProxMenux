"""Real dpkg contract shape and actual cached HealthMonitor method. No APT."""
import ast
import copy
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'AppImage/scripts'))
import kernel_reboot as kernel

def listing(*releases):
    return '\n'.join('installed\tproxmox-kernel-'+v+'-signed' for v in releases)+'\n'

class Reboot(unittest.TestCase):
    def setUp(self):
        self.uname=patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.0.14-25-pve'))
        self.uname.start()
        self.addCleanup(self.uname.stop)
        self.marker=patch.object(Path,'exists',return_value=False)
        self.marker.start()
        self.addCleanup(self.marker.stop)

    def check(self, output, rc=0):
        with patch.object(kernel.subprocess,'run',return_value=subprocess.CompletedProcess([],rc,output,'')) as call:
            result=kernel.reboot_status()
        if call.called:
            self.assertEqual(call.call_args.args[0][0],'dpkg-query')
            self.assertNotIn('apt',call.call_args.args[0])
        return result

    def test_installed_26_running_25_requires_reboot_without_marker_or_pending_updates(self):
        result=self.check(listing('7.0.14-25-pve','7.0.14-26-pve'))
        self.assertEqual(result['state'],'required')
        self.assertEqual(result['installed_kernel'],'7.0.14-26-pve')

    def test_old_kernel_meta_and_removed_config_are_not_new_installed_kernel(self):
        text=listing('7.0.14-25-pve','6.17.13-21-pve')+'installed\tproxmox-kernel-7.0\nconfig-files\tproxmox-kernel-7.0.14-26-pve-signed\n'
        self.assertEqual(self.check(text)['state'],'current')

    def test_reboot_into_new_kernel_clears_the_requirement(self):
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.0.14-26-pve')):
            self.assertEqual(self.check(listing('7.0.14-25-pve','7.0.14-26-pve'))['state'],'current')

    def test_version_comparison_is_numeric(self):
        self.assertEqual(self.check(listing('7.0.14-9-pve','7.0.14-100-pve'))['state'],'required')

    def test_legacy_pve_package_and_arch_suffix_are_supported(self):
        self.assertEqual(self.check('installed\tpve-kernel-7.0.14-26-pve:amd64\n')['state'],'required')

    def test_missing_empty_malformed_and_partial_are_unknown_not_zero(self):
        for text in ('','garbage','installed\tother-package\n','half-configured\tproxmox-kernel-7.0.14-26-pve-signed\n','bad-state\tfoo\n'):
            with self.subTest(text=text):
                self.assertEqual(self.check(text)['state'],'unknown')
        self.assertEqual(self.check(listing('7.0.14-26-pve'),rc=1)['state'],'unknown')

    def test_half_installed_kernel_is_reported_as_its_own_reason(self):
        text=('installed\tproxmox-kernel-7.0.14-25-pve-signed\nunpacked\tproxmox-kernel-7.0\n'
              'half-installed\tproxmox-kernel-7.0.14-28-pve-signed\nhalf-configured\tproxmox-kernel-7.0.14-29-pve-signed\n')
        result=self.check(text)
        self.assertEqual((result['state'],result.get('reason')),('unknown','partial_kernel'))
        check=kernel.with_reboot_status(dict(status='OK',checks={}),result)['checks']['reboot_required']
        self.assertEqual(check['status'],'UNKNOWN')
        self.assertIn('dpkg --configure -a',check['detail'])
        stale_marker='proxmox-kernel-7.0.14-20-pve-signed\n'
        with patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value=stale_marker):
            self.assertEqual(self.check(text)['state'],'required')

    def test_unreadable_listing_keeps_the_generic_unknown(self):
        result=self.check('',rc=1)
        self.assertEqual(result['state'],'unknown')
        self.assertNotIn('reason',result)
        detail=kernel.with_reboot_status(dict(status='OK',checks={}),result)['checks']['reboot_required']['detail']
        self.assertEqual(detail,'Could not determine whether a reboot is required')

    def test_timeout_and_read_error_are_unknown(self):
        for error in (subprocess.TimeoutExpired('dpkg-query',5),OSError('unreadable')):
            with patch.object(kernel.subprocess,'run',side_effect=error):
                self.assertEqual(kernel.reboot_status()['state'],'unknown')

    def test_unavailable_or_invalid_uname_never_probes_packages(self):
        with patch.object(kernel.os,'uname',side_effect=OSError('unknown')),patch.object(kernel.subprocess,'run') as packages:
            self.assertEqual(kernel.reboot_status()['state'],'unknown')
            packages.assert_not_called()
        for release in ('','invalid','7.0.14--pve'):
            with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release=release)),patch.object(kernel.subprocess,'run') as packages:
                self.assertEqual(kernel.reboot_status()['state'],'unknown')
                packages.assert_not_called()

    def test_stale_kernel_marker_from_older_branch_is_current(self):
        marker='proxmox-kernel-7.0.14-32-pve-signed\n'
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.3.7-1-pve')),patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value=marker):
            result=self.check(listing('7.3.7-1-pve','7.0.14-32-pve'))
        self.assertEqual(result['state'],'current')

    def test_stale_kernel_marker_still_uses_newer_installed_kernel(self):
        marker='proxmox-kernel-7.0.14-32-pve-signed\n'
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.3.7-1-pve')),patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value=marker):
            result=self.check(listing('7.3.7-1-pve','7.3.8-1-pve'))
        self.assertEqual(result['state'],'required')
        self.assertEqual(result['installed_kernel'],'7.3.8-1-pve')

    def test_stale_kernel_marker_keeps_the_reboot_while_a_kernel_is_half_installed(self):
        marker='proxmox-kernel-7.0.14-32-pve-signed\n'
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.3.7-1-pve')),patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value=marker):
            for output in ('unpacked\tproxmox-kernel-7.3.8-1-pve-signed\n','garbage\n'):
                self.assertEqual(self.check(output)['state'],'required')

    def test_marker_with_newer_kernel_requires_reboot_without_a_package_probe(self):
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='7.3.7-1-pve')),patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value='proxmox-kernel-7.3.8-1-pve-signed\n'),patch.object(kernel.subprocess,'run') as packages:
            result=kernel.reboot_status()
        self.assertEqual(result['state'],'required')
        self.assertEqual(result['installed_kernel'],'7.3.8-1-pve')
        packages.assert_not_called()

    def test_non_kernel_marker_never_requires_a_package_probe(self):
        with patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value='openssl\n'),patch.object(kernel.subprocess,'run') as packages:
            self.assertEqual(kernel.reboot_status()['state'],'required')
            packages.assert_not_called()

    def test_proxmenux_change_marker_requires_reboot_without_a_package_probe(self):
        with patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',return_value='ProxMenux: log2ram\n'),patch.object(kernel.subprocess,'run') as packages:
            result=kernel.reboot_status()
        self.assertEqual(result['state'],'required')
        self.assertEqual(result['changes'],['log2ram'])
        packages.assert_not_called()

    def test_marker_without_pkgs_requires_reboot_without_a_package_probe(self):
        with patch.object(Path,'exists',return_value=True),patch.object(Path,'read_text',side_effect=OSError('missing')),patch.object(kernel.subprocess,'run') as packages:
            self.assertEqual(kernel.reboot_status()['state'],'required')
            packages.assert_not_called()

    def test_non_pve_kernel_is_not_a_failed_pve_read(self):
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='6.12.0-amd64')),\
                patch.object(kernel,'PROC_VERSION',SimpleNamespace(read_text=lambda:'Linux version 6.12.0-amd64 (gcc 14) #1 SMP PREEMPT_DYNAMIC')),\
                patch.object(kernel.subprocess,'run') as packages:
            self.assertEqual(kernel.reboot_status()['state'],'not_applicable')
            packages.assert_not_called()

    def test_overlay_does_not_mutate_cache_or_hide_existing_error(self):
        for original in ('OK','UNKNOWN','WARNING','CRITICAL'):
            cache=dict(status=original,count=0,checks={'pending_updates':dict(status='OK')})
            before=copy.deepcopy(cache)
            result=kernel.with_reboot_status(cache,dict(state='required',running_kernel='old',installed_kernel='new'))
            self.assertEqual(cache,before)
            self.assertTrue(result['reboot_required'])
            self.assertEqual(result['status'],'INFO' if original=='OK' else original)
        result=kernel.with_reboot_status(dict(status='OK',checks={}),dict(state='unknown',running_kernel='old',installed_kernel=None))
        self.assertEqual(result['status'],'UNKNOWN')
        self.assertIsNone(result['reboot_required'])

    def test_actual_cached_health_path_refreshes_reboot_evidence_without_apt(self):
        source=ast.parse((ROOT/'AppImage/scripts/health_monitor.py').read_text())
        node=next(n for n in ast.walk(source) if isinstance(n,ast.FunctionDef) and n.name=='_check_updates')
        node.decorator_list=[]
        import __future__
        scope=dict(os=kernel.os,time=time,subprocess=kernel.subprocess)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'actual-health','exec',flags=__future__.annotations.compiler_flag),scope)
        for age in (0,590):
            cache=dict(status='OK',count=0,checks={})
            owner=SimpleNamespace(last_check_times={'updates_check':time.time()-age},cached_results={'updates_check':cache})
            with patch.object(kernel.os.path,'exists',return_value=True),patch.object(kernel.os.path,'getmtime',return_value=0),patch.object(kernel.subprocess,'run',return_value=subprocess.CompletedProcess([],0,listing('7.0.14-26-pve'),'')) as probe:
                result=scope['_check_updates'](owner)
            self.assertEqual(result['status'],'INFO')
            self.assertTrue(result['reboot_required'])
            self.assertEqual(cache,dict(status='OK',count=0,checks={}))
            self.assertEqual([call.args[0][0] for call in probe.call_args_list],['dpkg-query'])

    def test_actual_health_failure_paths_keep_independent_reboot_evidence(self):
        source=ast.parse((ROOT/'AppImage/scripts/health_monitor.py').read_text())
        node=next(n for n in ast.walk(source) if isinstance(n,ast.FunctionDef) and n.name=='_check_updates')
        import __future__
        scope=dict(os=kernel.os,time=time,subprocess=kernel.subprocess)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'actual-health','exec',flags=__future__.annotations.compiler_flag),scope)
        for age in (600,600.001):
            for error in (subprocess.TimeoutExpired('apt-get',30),OSError('fixture-unavailable')):
                owner=SimpleNamespace(last_check_times={'updates_check':time.time()-age},cached_results={})
                def command(args, **kwargs):
                    if args[0]=='dpkg-query':
                        return subprocess.CompletedProcess(args,0,listing('7.0.14-26-pve'),'')
                    raise error
                with patch.object(kernel.os.path,'exists',return_value=False),patch.object(kernel.subprocess,'run',side_effect=command) as probe:
                    result=scope['_check_updates'](owner)
                self.assertEqual(result['status'],'UNKNOWN')
                self.assertTrue(result['reboot_required'])
                self.assertEqual([call.args[0][0] for call in probe.call_args_list],['dpkg-query','apt-get'])


RPI_VERSION=('Linux version 6.18.65+rpt-rpi-v8 (builder) (aarch64-linux-gnu-gcc-14 (Debian 14.2.0-19) 14.2.0, '
             'GNU ld (GNU Binutils for Debian) 2.44) #1 SMP PREEMPT Debian 1:6.18.65-1+rpt1 (2026-11-27)\n')


def images(*rows):
    return ''.join('%s\tlinux-image-%s\t%s\n' % row for row in rows)


class DebianKernel(unittest.TestCase):
    """Kernels packaged as linux-image-<release>, such as Raspberry Pi OS."""
    def setUp(self):
        for target in (patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='6.18.65+rpt-rpi-v8')),
                       patch.object(Path,'exists',return_value=False),
                       patch.object(kernel,'PROC_VERSION',SimpleNamespace(read_text=lambda:RPI_VERSION))):
            target.start()
            self.addCleanup(target.stop)

    def check(self, listing):
        def run(args, **kwargs):
            if args[0]=='dpkg-query':
                self.assertEqual(args[-1],'linux-image-*')
                return subprocess.CompletedProcess(args,0,listing,'')
            self.assertEqual(args[:2],['dpkg','--compare-versions'])
            newer=tuple(map(int,re.findall(r'\d+',args[2])))>tuple(map(int,re.findall(r'\d+',args[4])))
            return subprocess.CompletedProcess(args,0 if newer else 1,'','')
        with patch.object(kernel.subprocess,'run',side_effect=run) as calls:
            result=kernel.reboot_status()
        self.assertTrue(all('apt' not in call.args[0][0] for call in calls.call_args_list))
        return result

    BASE=(('installed','6.18.65+rpt-rpi-v8','1:6.18.65-1+rpt1'),('installed','6.18.65+rpt-rpi-2712','1:6.18.65-1+rpt1'),
          ('installed','rpi-v8','1:6.18.65-1+rpt1'))

    def test_running_package_unchanged_is_current(self):
        self.assertEqual(self.check(images(*self.BASE))['state'],'current')

    def test_package_upgraded_in_place_requires_reboot(self):
        rows=(('installed','6.18.65+rpt-rpi-v8','1:6.18.65-1+rpt2'),)+self.BASE[1:]
        result=self.check(images(*rows))
        self.assertEqual((result['state'],result['reason']),('required','kernel'))
        self.assertIn('6.18.65-1+rpt2',result['installed_kernel'])
        self.assertIn('6.18.65-1+rpt1',result['running_kernel'])

    def test_newer_kernel_of_the_same_flavour_requires_reboot(self):
        rows=self.BASE+(('installed','6.18.70+rpt-rpi-v8','1:6.18.70-1+rpt1'),)
        result=self.check(images(*rows))
        self.assertEqual((result['state'],result['installed_kernel']),('required','6.18.70+rpt-rpi-v8'))

    def test_newer_kernel_of_another_flavour_or_removed_is_ignored(self):
        rows=self.BASE+(('installed','6.18.80+rpt-rpi-2712','1:6.18.80-1+rpt1'),
                        ('config-files','6.18.90+rpt-rpi-v8','1:6.18.90-1+rpt1'))
        self.assertEqual(self.check(images(*rows))['state'],'current')

    def test_package_in_transition_is_unknown(self):
        rows=self.BASE+(('unpacked','6.18.70+rpt-rpi-v8','1:6.18.70-1+rpt1'),)
        result=self.check(images(*rows))
        self.assertEqual((result['state'],result.get('reason')),('unknown','partial_kernel'))

    def test_kernel_without_its_package_is_not_applicable(self):
        self.assertEqual(self.check(images(self.BASE[1]))['state'],'not_applicable')

    def test_newer_kernel_after_the_running_package_was_removed_requires_reboot(self):
        rows=(self.BASE[1],('installed','6.18.70+rpt-rpi-v8','1:6.18.70-1+rpt1'))
        result=self.check(images(*rows))
        self.assertEqual((result['state'],result['installed_kernel']),('required','6.18.70+rpt-rpi-v8'))
        rows=(self.BASE[1],('installed','6.18.60+rpt-rpi-v8','1:6.18.60-1+rpt1'))
        self.assertEqual(self.check(images(*rows))['state'],'current')

    def test_debian_abi_number_is_not_part_of_the_flavour(self):
        with patch.object(kernel.os,'uname',return_value=SimpleNamespace(release='6.1.0-25-amd64')),\
                patch.object(kernel,'PROC_VERSION',SimpleNamespace(read_text=lambda:'Linux version 6.1.0-25-amd64 (gcc (Debian 12.2.0-14) 12.2.0) #1 SMP PREEMPT_DYNAMIC Debian 6.1.106-3 (2024-08-26)')):
            rows=(('installed','6.1.0-25-amd64','6.1.106-3'),('installed','6.1.0-26-amd64','6.1.112-1'))
            self.assertEqual(self.check(images(*rows))['installed_kernel'],'6.1.0-26-amd64')


if __name__=='__main__':
    unittest.main(verbosity=2)
