"""Exercise the actual update and recovery orchestration with a simulated PVE API.

Unused volumes must leave the old CT before destroy/restore and return before
validation/commit, including an interruption during volume reassignment.
"""
import contextlib
import copy
import json
from pathlib import Path
import re
import socket
import sys
import tempfile
import unittest
import unittest.mock
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'remote'))
import oci_instances as instances
import oci_instance_transaction as transaction
from test_modify_review import installation
from test_modify_image_reuse import NEW


class UpdateRetainedDiskTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)/'instances'
        self.archive=Path(temp.name)/'image.tar';self.archive.write_bytes(b'verified fixture')
        self.backup=Path(temp.name)/'backup.tar.zst';self.backup.write_bytes(b'verified backup')
        self.saved,config=installation()
        self.base_config=config
        # A pct restore that knows the identity override, as the hosts that write identities have.
        knows=patch('oci_installation_state.restore_knows_identity',return_value=True);knows.start()
        self.addCleanup(knows.stop)
        config+=b'unused0: local-zfs:subvol-115-disk-1\nunused2: local-zfs:subvol-115-disk-2\n'
        self.saved['observed'].update(config=config.decode(),config_sha256=transaction.sha(config))
        self.saved['observed']['archive_path']=str(self.archive)
        self.image=copy.deepcopy(self.saved['observed']['image']);self.image['manifest_digest']=NEW
        self.configs={115:config};self.commands=[];self.fail_install=False;self.interrupt_return=False
        # Volume contents, the volumes Proxmox destroyed and a hook to stop a command after it ran.
        self.data={};self.destroyed=[];self.disks=iter(range(10,1000));self.restore_config=None;self.interrupt=None
        self.restores=[]
        self.fail_after_reuse=False;self.backed_up={}
        # How the running application answers each address, and the template the installer got.
        self.status=b'status: running';self.answer=lambda url:(b'200',0);self.installed=None
        self.uptime=86400
        # What pvesm status and pct df report: room enough unless a test says otherwise.
        self.pvesm=b'Name Type Status Total Used Available %\nlocal-zfs zfspool active 100000000 1000000 99000000 1.00%\n'
        self.df=b'MP Volume Size Used Avail Use% Path\nrootfs local-zfs:subvol-115-disk-0 8.0G 1.0G 7.0G 12.5 /\n'
        instances.write(instances.location(self.root,115),self.saved)
        def config_line(vmid,key,value):
            before=self.configs[vmid]
            result=b''.join(line for line in before.splitlines(keepends=True) if not line.startswith((key+': ').encode()))
            self.configs[vmid]=result+(key+': '+value+'\n').encode()
        def run(*args):
            self.commands.append(args)
            if args[0]=='zstd':
                self.assertEqual(args[1:],('-t',str(self.backup)))
                return b''
            if args==('pvesm','status'):return self.pvesm
            if args[:2]==('pvesh','get'):
                if args[2]=='/cluster/nextid':return b'900'
                return json.dumps([{'vmid':vmid,'type':'lxc','node':socket.gethostname().split('.')[0]}
                                   for vmid in self.configs]).encode() if args[2]=='/cluster/resources' else b'[]'
            self.assertEqual(args[0],'pct',args)
            action,vmid=args[1],int(args[2])
            if action=='config':return self.configs[vmid]
            if action=='status':return self.status
            if action=='df':return self.df
            if action in ('start','shutdown','stop'):return b''
            if action=='create':
                marker=args[args.index('--description')+1]
                self.configs[vmid]=f'description: {marker}\nrootfs: local-zfs:subvol-{vmid}-disk-0\n'.encode()
            elif action=='destroy':
                self.assertFalse(transaction.unused_volumes(self.configs[vmid]),'would destroy retained data')
                volumes=[m['volume'] for m in transaction.mounts(self.configs[vmid]).values()]
                self.assertFalse([v for v in volumes if self.data.get(v)],'would destroy attached data')
                self.destroyed+=volumes
                del self.configs[vmid]
            elif action=='set':
                for index in range(3,len(args),2):config_line(vmid,args[index][2:],args[index+1])
            elif action=='move-volume' and args[3].startswith('mp'):
                # PVE keeps the mount options and gives the volume a name of the target.
                key,target,target_key=args[3],int(args[5]),args[7]
                value=transaction.parse_config(self.configs[vmid])[key]
                self.assertNotIn(target_key,transaction.parse_config(self.configs[target]))
                self.configs[vmid]=self.configs[vmid].replace((key+': '+value+'\n').encode(),b'')
                volume,options=value.split(',',1)
                moved=f"{volume.split(':')[0]}:subvol-{target}-disk-{next(self.disks)}"
                if volume in self.data:self.data[moved]=self.data.pop(volume)
                config_line(target,target_key,moved+','+options)
            elif action=='move-volume':
                key,target,target_key=args[3],int(args[5]),args[7]
                volume=transaction.unused_volumes(self.configs[vmid])[key]
                line=(key+': '+volume+'\n').encode()
                self.configs[vmid]=self.configs[vmid].replace(line,b'')
                volume=volume.replace('subvol-'+str(vmid)+'-','subvol-'+str(target)+'-')
                config_line(target,target_key,volume)
                if self.interrupt_return and target==115:
                    self.interrupt_return=False
                    raise RuntimeError('interrupted return after PVE reassignment')
            elif action=='restore':
                # vzdump does not contain detached disks; restore skips unusedN.
                self.assertFalse(transaction.unused_volumes(self.configs.get(vmid,b'')))
                self.destroyed+=[m['volume'] for m in transaction.mounts(self.configs.get(vmid,b'')).values()]
                # Every volume of the saved configuration is created again: those
                # in the backup with their content, the others empty. Each one
                # given to the restore goes where it says; with none given, all
                # go to the storage of the restore, and a mount point left out
                # of explicit ones is not restored.
                self.restores.append(args)
                given=dict(zip(args[4::2],args[5::2]))
                restored=self.restore_config or self.base_config
                for mount in transaction.mounts(restored).values():
                    line=(mount['key']+': '+mount['value']+'\n').encode()
                    if '--rootfs' in given and '--'+mount['key'] not in given:
                        restored=restored.replace(line,b'');continue
                    value=given.get('--'+mount['key'],given['--storage']+':1,'+mount['value'].split(',',1)[1])
                    volume=f"{value.split(':')[0]}:subvol-{vmid}-disk-{next(self.disks)}"
                    self.data[volume]=self.backed_up.get(mount['mp'],'') if mount.get('backup')=='1' else ''
                    restored=restored.replace(line,(mount['key']+': '+volume+','+value.split(',',1)[1]+'\n').encode())
                self.configs[vmid]=restored
            else:self.fail('Unexpected PVE command: '+str(args))
            if self.interrupt and self.interrupt(args):
                self.interrupt=None
                raise RuntimeError('interrupted after '+' '.join(args))
            return b''
        def install(root,journal,state,progress=None):
            self.installed=copy.deepcopy(state['runtime_template'])
            if self.fail_install:raise RuntimeError('installer failed after old rootfs was removed')
            self.configs[state['vmid']]=self.base_config
            # Raw lxc.* lines the user added are written back as they are.
            self.configs[state['vmid']]+=b''.join(line.encode()+b'\n' for line in state['runtime_deployment'].get('custom_lxc',[]))
            # The installer takes back each reused volume and writes the options of the record.
            deployment=state['runtime_deployment']
            for index,reused in enumerate(deployment.get('transaction_reuse_mounts',[])):
                run('pct','move-volume',str(deployment['transaction_source_vmid']),reused['key'],
                    '--target-vmid',str(state['vmid']),'--target-volume',f'mp{index}')
                mount=next(m for m in deployment['mounts'] if m['container_path']==reused['container_path'])
                volume=transaction.parse_config(self.configs[state['vmid']])[f'mp{index}'].split(',',1)[0]
                run('pct','set',str(state['vmid']),f'--mp{index}',
                    f"{volume},mp={mount['container_path']},backup={int(mount['backup'])},size={mount['size_gb']}G"
                    +''.join(f",{name}={value}" for name,value in mount.get('proxmox_options',{}).items()))
            if self.fail_after_reuse:raise RuntimeError('installer failed after taking the volumes back')
        def observe(vmid,identity,archive,digest,image=None):
            observed=copy.deepcopy(self.saved['observed'])
            observed.update(config=self.configs[vmid].decode(),config_sha256=transaction.sha(self.configs[vmid]),
                            image=copy.deepcopy(image or self.image),resolved_registry_digest=digest)
            return observed
        original_exists=Path.exists
        def exists(path):
            match=re.fullmatch(r'/etc/pve/lxc/([0-9]+)\.conf',str(path))
            return int(match[1]) in self.configs if match else original_exists(path)
        patches=[patch.object(transaction,'run',side_effect=run),patch.object(transaction,'open_log'),
            patch.object(transaction,'log'),patch.object(transaction,'stop'),
            patch.object(transaction,'check_archive'),patch.object(transaction,'check_host_network'),patch.object(transaction.layer_paths,'prepare',return_value=None),patch.object(transaction,'creatable_archive',side_effect=contextlib.nullcontext),patch.object(transaction,'image_from_archive',return_value=self.image),
            patch.object(transaction,'verified_backup',return_value=self.backup),
            patch.object(transaction,'install_candidate',side_effect=install),
            patch.object(transaction,'healthcheck',return_value='running'),
            patch.object(transaction,'probe_address',return_value=(['curl'],'192.0.2.15')),
            patch.object(transaction,'probe_http',side_effect=lambda args:self.answer(args[-1])),
            patch.object(transaction,'LEARN_SECONDS',0),
            patch.object(transaction,'container_uptime',side_effect=lambda vmid:self.uptime),
            patch.object(transaction,'candidate_host_sources',return_value={}),
            patch.object(transaction,'prune_backups'),patch.object(transaction.image_cache,'prune',return_value=[]),
            patch.object(transaction,'carry_record',return_value=True),
            patch.object(transaction,'cleanup_restored_format_dirs'),patch.object(transaction.runtime_settings,'restore'),
            patch.object(transaction.work_backup,'locate',side_effect=lambda directory,*a:directory),
            patch.object(instances,'observe',side_effect=observe),patch.object(Path,'exists',exists)]
        for p in patches:p.start();self.addCleanup(p.stop)
        self.addCleanup(transaction._run.update,journal=None)

    def apply(self,**kwargs):return transaction.apply(self.root,115,self.archive,'update',registry_digest=NEW,**kwargs)

    def journal(self):return next(instances.location(self.root,115).parent.glob('transactions/*/transaction.json'))

    def test_unsafe_import_is_rejected_before_stopping_or_backing_up(self):
        original=dict(self.configs)
        with patch.object(transaction.layer_paths,'prepare',side_effect=ValueError('unsafe layer path')):
            with self.assertRaisesRegex(ValueError,'unsafe layer path'):
                self.apply()
        transaction.stop.assert_not_called()
        transaction.verified_backup.assert_not_called()
        self.assertEqual(self.configs,original)
        self.assertFalse(instances.read(self.root,115).get('pending_transaction'))

    def assert_retained(self):
        self.assertEqual(transaction.unused_volumes(self.configs[115]),{
            'unused0':'local-zfs:subvol-115-disk-1','unused2':'local-zfs:subvol-115-disk-2'})
        self.assertNotIn(900,self.configs)
        self.assertFalse(any(args[:2]==('pct','set') and '--delete' in args for args in self.commands))

    def test_update_keeps_detached_disks_and_the_next_update_preflight_accepts_them(self):
        self.apply();self.assert_retained()
        saved=instances.read(self.root,115)
        self.assertEqual(saved['status'],'installed')
        self.assertEqual(saved['observed']['image']['manifest_digest'],NEW)
        transaction.preflight(saved,copy.deepcopy(saved),self.configs[115])
        self.assertEqual(json.loads(self.journal().read_text())['phase'],'committed')

    def test_failed_install_restores_both_backup_and_detached_disks(self):
        self.fail_install=True
        with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
        transaction.recover(self.root,self.journal())
        self.assert_retained()
        self.assertEqual(instances.read(self.root,115)['observed']['image'],self.saved['observed']['image'])
        self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')

    def test_update_command_recovers_a_failed_replacement_without_manual_recovery(self):
        import oci_update_current as update
        self.fail_install = True
        with patch.object(update, 'update', side_effect=lambda *a: self.apply()), \
                patch.object(instances, 'ROOT', self.root), \
                patch.object(update, 'os', Mock(geteuid=lambda: 0)), \
                patch.object(sys, 'argv', ['oci_update_current.py', '115']), \
                patch.object(transaction, 'report_error'), \
                patch.object(transaction, 'recovery_hint') as hint:
            self.assertEqual(update.main(), 1)
        self.assert_retained()
        self.assertEqual(instances.read(self.root,115)['status'], 'installed')
        self.assertEqual(instances.read(self.root,115)['observed']['image'],self.saved['observed']['image'])
        self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')
        hint.assert_not_called()

    def test_update_command_keeps_the_recovery_hint_when_rollback_is_blocked(self):
        import oci_update_current as update
        self.fail_install = True
        with patch.object(update, 'update', side_effect=lambda *a: self.apply()), \
                patch.object(instances, 'ROOT', self.root), \
                patch.object(update, 'os', Mock(geteuid=lambda: 0)), \
                patch.object(sys, 'argv', ['oci_update_current.py', '115']), \
                patch.object(transaction, 'report_error'), \
                patch.object(transaction, 'recover', side_effect=ValueError('configuration changed')), \
                patch.object(transaction, 'recovery_hint') as hint:
            self.assertEqual(update.main(), 1)
        hint.assert_called_once_with()
        self.assertEqual(instances.read(self.root,115)['status'], 'updating')
        self.assertNotEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')

    def test_recovery_after_parking_data_returns_the_original_unused_disks(self):
        with self.assertRaisesRegex(RuntimeError,'Lab interruption'):self.apply(interrupt_after='data-parked')
        transaction.recover(self.root,self.journal());self.assert_retained()

    def onboot(self):return transaction.parse_config(self.configs[115]).get('onboot','0')

    def test_the_container_is_not_started_at_boot_while_its_data_is_moved_aside(self):
        with self.assertRaisesRegex(RuntimeError,'Lab interruption'):self.apply(interrupt_after='data-parked')
        self.assertEqual(self.onboot(),'0')
        self.assertTrue(json.loads(self.journal().read_text())['start_at_boot_held'])
        transaction.recover(self.root,self.journal())
        self.assertEqual(self.onboot(),'1')

    def test_an_interruption_before_any_data_moved_gives_the_start_at_boot_back_without_a_restore(self):
        self.interrupt=lambda args:args==('pct','set','115','--onboot','0')
        with self.assertRaisesRegex(RuntimeError,'interrupted after'):self.apply()
        self.assertEqual(self.onboot(),'0')
        transaction.recover(self.root,self.journal())
        self.assertEqual(self.onboot(),'1')
        self.assertEqual(self.restores,[])
        self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')

    def test_the_automatic_recovery_accepts_a_container_whose_start_at_boot_is_held(self):
        self.interrupt=lambda args:args==('pct','set','115','--onboot','0')
        with self.assertRaisesRegex(RuntimeError,'interrupted after'):self.apply()
        self.assertTrue(transaction.recover_untouched(self.root,self.journal()))
        self.assertEqual(self.onboot(),'1')
        self.assertEqual(instances.read(self.root,115)['status'],'installed')

    def test_a_completed_update_keeps_the_start_at_boot_of_the_record(self):
        self.apply()
        self.assertEqual(self.onboot(),'1')

    def test_recovery_handles_an_interruption_while_returning_unused_disks(self):
        self.interrupt_return=True
        with self.assertRaisesRegex(RuntimeError,'interrupted return'):self.apply()
        transaction.recover(self.root,self.journal());self.assert_retained()

    def test_failed_runtime_check_recovers_disks_already_returned_to_the_candidate(self):
        with patch.object(transaction.gpu_devices,'validate_runtime',side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError,'invalid runtime'):self.apply()
            transaction.recover(self.root,self.journal())
        self.assert_retained()
        restore, = (args for args in self.commands if args[:2] == ('pct', 'restore'))
        self.assertNotIn('--allow-identity-mismatch', restore)

    def test_recovery_without_its_own_holder_leaves_the_running_candidate_untouched(self):
        with self.assertRaisesRegex(RuntimeError, 'Lab interruption'):
            self.apply(interrupt_after='candidate-installed')
        journal = self.journal()
        state = json.loads(journal.read_text())
        state['phase'] = 'installing-candidate'
        instances.write(journal, state)
        self.configs[115] += b'mp0: local-zfs:subvol-115-disk-3,mp=/config,backup=1\n'
        candidate = self.configs[115]
        pending = instances.read(self.root, 115)
        self.configs.pop(900)
        for scenario in ('absent holder', 'reused holder', 'detached disks only', 'no candidate'):
            with self.subTest(scenario=scenario):
                self.configs.pop(900, None)
                self.configs[115] = candidate
                if scenario == 'reused holder':
                    self.configs[900] = b'hostname: unrelated\n'
                elif scenario == 'detached disks only':
                    self.configs[115] = self.base_config
                elif scenario == 'no candidate':
                    del self.configs[115]
                journal_state = copy.deepcopy(state)
                if scenario == 'absent holder':
                    journal_state['retained_unused'] = {}
                    self.configs[115] = b''.join(line for line in candidate.splitlines(keepends=True)
                                                 if not line.startswith(b'unused'))
                instances.write(journal, journal_state)
                before = dict(self.configs)
                self.commands.clear()
                transaction.stop.reset_mock()
                with self.assertRaisesRegex(ValueError, 'no temporary container|VMID was reused'):
                    transaction.recover(self.root, journal)
                transaction.stop.assert_not_called()
                transaction.healthcheck.assert_not_called()
                self.assertEqual(self.configs, before)
                self.assertFalse(any(args[:2] in (('pct', 'set'), ('pct', 'move-volume'),
                                                  ('pct', 'restore'), ('pct', 'destroy'))
                                     for args in self.commands))
                self.assertEqual(instances.read(self.root, 115), pending)
                self.assertEqual(json.loads(journal.read_text()), journal_state)
                self.assertTrue(self.backup.is_file())

    def test_recovery_restores_verified_backup_over_recreated_pve_93_guest(self):
        original_meta = b'meta: ctime=1,uid=original\n'
        self.configs[115] += original_meta
        self.base_config += original_meta
        self.saved['observed'].update(config=self.configs[115].decode(),
                                      config_sha256=transaction.sha(self.configs[115]))
        instances.write(instances.location(self.root, 115), self.saved)

        def recreate(*args, **kwargs):
            self.configs[115] = self.base_config.replace(original_meta, b'meta: uid=recreated,ctime=2\n')

        with patch.object(transaction, 'install_candidate', side_effect=recreate), \
                patch.object(transaction.gpu_devices, 'validate_runtime',
                             side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
            self.assertTrue(transaction.recover_failed_update(self.root, self.journal()))

        restore, = (args for args in self.commands if args[:2] == ('pct', 'restore'))
        self.assertEqual(restore[-2:], ('--allow-identity-mismatch', '1'))
        self.assert_retained()
        self.assertEqual(json.loads(self.journal().read_text())['phase'], 'rolled-back')

    def test_a_pct_without_the_identity_option_restores_without_it(self):
        """The identity comes with the guest library and the option with pct,
        which Proxmox VE upgrades apart: an older pct neither knows the option
        nor checks identities, and restores the backup without it."""
        self.configs[115] += b'meta: ctime=1,uid=original\n'
        self.base_config += b'meta: ctime=1,uid=original\n'
        self.saved['observed'].update(config=self.configs[115].decode(),
                                      config_sha256=transaction.sha(self.configs[115]))
        instances.write(instances.location(self.root, 115), self.saved)
        pve = transaction.run.side_effect

        def run(*args):
            if args[:2] == ('pct', 'restore') and '--allow-identity-mismatch' in args:
                raise RuntimeError('Unknown option: allow-identity-mismatch')
            return pve(*args)

        transaction.run.side_effect = run
        with patch('oci_installation_state.restore_knows_identity', return_value=False), \
                patch.object(transaction.gpu_devices, 'validate_runtime',
                             side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
            self.assertTrue(transaction.recover_failed_update(self.root, self.journal()))
        restore, = (args for args in self.commands if args[:2] == ('pct', 'restore'))
        self.assertNotIn('--allow-identity-mismatch', restore)
        self.assert_retained()
        self.assertEqual(json.loads(self.journal().read_text())['phase'], 'rolled-back')

    def pve_93_guest_identities(self):
        """A guest created before Proxmox VE 9.3 has no identity until its
        next configuration write, the backup itself; the container created
        again gets another one. Proxmox then refuses to restore the backup
        over it without the override."""
        backup_uid = 'ts6nhe6vdfexc3cxi4do'
        backup = transaction.verified_backup.return_value

        def back_up(*args, **kwargs):
            self.configs[115] += f'meta: rtime=1,uid={backup_uid}\n'.encode()
            return backup

        install = transaction.install_candidate.side_effect

        def recreate(*args, **kwargs):
            install(*args, **kwargs)
            self.configs[115] += b'meta: ctime=2,rtime=2,uid=2yz5wagwiyyuaf4ljn7s\n'

        pve = transaction.run.side_effect

        def run(*args):
            if args[:2] == ('pct', 'restore'):
                meta = transaction.parse_config(self.configs.get(int(args[2]), b'')).get('meta', '')
                found = re.search(r'uid=([a-z0-9]+)', meta)
                if found and found[1] != backup_uid and '--allow-identity-mismatch' not in args:
                    self.commands.append(args)
                    raise RuntimeError('pct failed with exit code 255')
            return pve(*args)

        transaction.verified_backup.side_effect = back_up
        transaction.install_candidate.side_effect = recreate
        transaction.run.side_effect = run

    def test_recovery_restores_over_a_recreated_guest_whose_identity_came_with_the_backup(self):
        self.pve_93_guest_identities()
        self.assertNotIn(b'meta:', self.configs[115])
        with patch.object(transaction.gpu_devices, 'validate_runtime',
                          side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
            self.assertNotIn('uid=', json.loads(self.journal().read_text())['before_config'])
            self.assertTrue(transaction.recover_failed_update(self.root, self.journal()))
        restore, = (args for args in self.commands if args[:2] == ('pct', 'restore'))
        self.assertEqual(restore[-2:], ('--allow-identity-mismatch', '1'))
        self.assert_retained()
        self.assertEqual(instances.read(self.root, 115)['status'], 'installed')
        self.assertEqual(json.loads(self.journal().read_text())['phase'], 'rolled-back')

    def test_a_recovery_refused_for_the_guest_identity_can_be_run_again(self):
        self.pve_93_guest_identities()
        with patch.object(transaction.gpu_devices, 'validate_runtime',
                          side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
            # The recovery of an engine that did not pass the override.
            with patch.object(transaction, 'guest_identity_override', return_value=[]):
                self.assertFalse(transaction.recover_failed_update(self.root, self.journal()))
            self.assertEqual(json.loads(self.journal().read_text())['phase'], 'restoring-backup')
            self.assertEqual(instances.read(self.root, 115)['status'], 'updating')
            self.assertTrue(self.backup.is_file())
            transaction.recover(self.root, self.journal())
        refused, restored = (args for args in self.commands if args[:2] == ('pct', 'restore'))
        self.assertNotIn('--allow-identity-mismatch', refused)
        self.assertEqual(restored[-2:], ('--allow-identity-mismatch', '1'))
        self.assert_retained()
        self.assertEqual(instances.read(self.root, 115)['status'], 'installed')
        self.assertEqual(json.loads(self.journal().read_text())['phase'], 'rolled-back')

    def test_a_guest_of_another_installation_is_never_restored_over(self):
        self.pve_93_guest_identities()
        with patch.object(transaction.gpu_devices, 'validate_runtime',
                          side_effect=[RuntimeError('invalid runtime'), None]):
            with self.assertRaisesRegex(RuntimeError, 'invalid runtime'):
                self.apply()
        self.configs[115] = self.configs[115].replace(self.saved['installation_id'].encode(), b'another-guest')
        with self.assertRaisesRegex(ValueError, 'VMID was reused'):
            transaction.recover(self.root, self.journal())
        self.assertFalse(any(args[:2] == ('pct', 'restore') for args in self.commands))

    # A volume the user left out of backups: vzdump does not hold its content,
    # so every path must give the same volume back, still with backup=0.
    UNBACKED=b'mp0: local-zfs:subvol-115-disk-5,mp=/data,backup=0,size=1G,replicate=0\n'

    def with_unbacked_volume(self):
        config=self.base_config+self.UNBACKED
        self.configs[115]=config;self.restore_config=config
        self.data['local-zfs:subvol-115-disk-5']='user data'
        self.saved['deployment']['mounts']=[{'type':'managed-volume','source':'local-zfs','size_gb':1,
            'container_path':'/data','backup':False,'read_only':False,'proxmox_options':{'replicate':'0'}}]
        self.saved['observed'].update(config=config.decode(),config_sha256=transaction.sha(config))
        instances.write(instances.location(self.root,115),self.saved)

    def assert_unbacked_kept(self,options='mp=/data,backup=0,size=1G,replicate=0'):
        mount=transaction.mounts(self.configs[115])['/data']
        self.assertEqual(self.data[mount['volume']],'user data')
        self.assertEqual(mount['value'].split(',',1)[1],options)
        self.assertNotIn(900,self.configs)
        self.assertFalse([volume for volume in self.destroyed if self.data.get(volume)])
        self.assertIs(instances.read(self.root,115)['deployment']['mounts'][0]['backup'],False)

    def test_update_keeps_a_volume_left_out_of_backups(self):
        self.with_unbacked_volume();self.apply()
        self.assert_unbacked_kept()
        saved=instances.read(self.root,115)
        self.assertEqual(saved['status'],'installed')
        transaction.preflight(saved,copy.deepcopy(saved),self.configs[115])

    def test_recovery_gives_back_a_volume_left_out_of_backups(self):
        for failure in ('fail_install','fail_after_reuse'):
            with self.subTest(failure=failure):
                self.setUp();self.with_unbacked_volume();setattr(self,failure,True)
                with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
                with patch.object(transaction,'msg_info2') as notice:
                    transaction.recover(self.root,self.journal())
                self.assert_unbacked_kept()
                # The empty volume Proxmox restored in its place left with the temporary container.
                self.assertIn('',[self.data.get(volume) for volume in self.destroyed])
                notice.assert_any_call('Volumes left out of backups keep their current content; the backup does not restore them.')
                self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')

    def test_recovery_after_parking_data_gives_back_a_volume_left_out_of_backups(self):
        self.with_unbacked_volume()
        with self.assertRaisesRegex(RuntimeError,'Lab interruption'):self.apply(interrupt_after='data-parked')
        transaction.recover(self.root,self.journal());self.assert_unbacked_kept()

    def test_an_interrupted_return_of_the_volume_converges_on_the_next_recovery(self):
        points={'backup restored':lambda a:a[:2]==('pct','restore'),
                'empty volume renamed':lambda a:a[:3]==('pct','set','115') and 'transaction-retained' in a[-1],
                'empty volume parked':lambda a:a[:3]==('pct','move-volume','115'),
                'original returned':lambda a:a[:3]==('pct','move-volume','900') and a[3].startswith('mp')}
        for point,interrupt in points.items():
            with self.subTest(point=point):
                self.setUp();self.with_unbacked_volume();self.fail_install=True
                with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
                self.interrupt=interrupt
                with self.assertRaisesRegex(RuntimeError,'interrupted after'):
                    transaction.recover(self.root,self.journal())
                transaction.recover(self.root,self.journal())
                self.assert_unbacked_kept()
                self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')

    def test_a_temporary_container_holding_a_volume_left_out_of_backups_is_not_discarded(self):
        self.with_unbacked_volume();self.fail_install=True
        with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
        state=json.loads(self.journal().read_text())
        self.assertIn('/data',transaction.mounts(self.configs[900]))
        with patch.object(transaction,'msg_warn') as warning:
            self.assertFalse(transaction.release_stage(state,discard=True))
            self.assertFalse(transaction.discard_stage(state))
        self.assertIn(900,self.configs)
        self.assertEqual(self.data[transaction.mounts(self.configs[900])['/data']['volume']],'user data')
        self.assertIn('CT 900',warning.call_args[0][0])

    def with_check(self,check):
        self.saved['template']['proxmox']['installer_profile']['startup_healthcheck']=check
        instances.write(instances.location(self.root,115),self.saved)

    def installed_check(self):
        return self.installed['proxmox']['installer_profile']['startup_healthcheck']

    OPENCLOUD={'scheme':'https','port':9200,'path':'/','timeout_seconds':240,'request_timeout_seconds':15,
               'stability_seconds':4,'verify_tls':False}

    def test_an_https_recipe_served_over_http_is_checked_over_http_without_saving_it(self):
        self.with_check(dict(self.OPENCLOUD))
        # Behind a proxy that ends TLS, the application serves plain HTTP.
        self.answer=lambda url:(b'',0) if url.startswith('http://') else (b'',35)
        with patch.object(transaction,'msg_ok') as ok:self.apply()
        learned=dict(self.OPENCLOUD,scheme='http')
        self.assertEqual(self.installed_check(),learned)
        self.assertEqual(json.loads(self.journal().read_text())['probed_healthcheck'],learned)
        self.assertEqual(json.loads(self.journal().read_text())['runtime_template']['proxmox']['installer_profile']
                         ['startup_healthcheck'],learned)
        saved=instances.read(self.root,115)
        self.assertEqual(saved['status'],'installed')
        self.assertEqual(saved['template']['proxmox']['installer_profile']['startup_healthcheck'],self.OPENCLOUD)
        self.assertTrue(any('http://192.0.2.15:9200/' in str(c.args[0]) for c in ok.call_args_list))

    def test_an_application_that_asks_for_a_login_accepts_any_status(self):
        self.with_check(dict(self.OPENCLOUD,scheme='http'))
        def answer(args):
            if args[-1].startswith('https://'):return b'',35
            return (b'401',0) if '-w' in args else (b'',22)
        with patch.object(transaction,'probe_http',side_effect=answer):self.apply()
        self.assertEqual(self.installed_check(),dict(self.OPENCLOUD,scheme='http',accept_any_status=True))

    def test_an_application_that_does_not_answer_only_has_to_keep_running(self):
        self.with_check(dict(self.OPENCLOUD))
        self.answer=lambda url:(b'',7)
        with patch.object(transaction,'msg_warn') as warning:self.apply()
        self.assertEqual(self.installed_check(),transaction.RUNNING_CHECK)
        self.assertIn('does not answer',warning.call_args.args[0])
        self.assertEqual(instances.read(self.root,115)['template']['proxmox']['installer_profile']
                         ['startup_healthcheck'],self.OPENCLOUD)

    def test_a_stopped_container_is_not_asked_and_only_has_to_keep_running(self):
        self.with_check(dict(self.OPENCLOUD))
        self.status=b'status: stopped'
        with patch.object(transaction,'probe_http') as probe,patch.object(transaction,'msg_warn') as warning:
            self.apply()
        probe.assert_not_called()
        self.assertEqual(self.installed_check(),transaction.RUNNING_CHECK)
        self.assertIn('stopped',warning.call_args.args[0])
        # A failure would check the restored installation the same way.
        self.assertEqual(json.loads(self.journal().read_text())['probed_healthcheck'],transaction.RUNNING_CHECK)

    def test_an_application_started_recently_keeps_its_own_check(self):
        self.with_check(dict(self.OPENCLOUD))
        self.answer=lambda url:(b'',7)
        self.uptime=30
        with patch.object(transaction,'msg_warn') as warning:self.apply()
        self.assertEqual(self.installed_check(),self.OPENCLOUD)
        self.assertIn('own check',warning.call_args.args[0])

    def test_the_recovery_checks_the_restored_installation_the_way_it_answered(self):
        self.with_check(dict(self.OPENCLOUD))
        self.answer=lambda url:(b'',0) if url.startswith('http://') else (b'',35)
        self.fail_install=True
        with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
        transaction.recover(self.root,self.journal())
        self.assertEqual(transaction.healthcheck.call_args.kwargs['check'],dict(self.OPENCLOUD,scheme='http'))
        self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')
        self.assertEqual(instances.read(self.root,115)['status'],'installed')


    # Raw lxc.* lines the user added in Proxmox are carried to the new
    # container as they are, and are not compared with what the record plans.
    TMPFS_LINE='lxc.mount.entry: tmpfs var/cache/app tmpfs rw,nosuid,size=64M,create=dir 0 0'
    FILE_LINE='lxc.mount.entry: /srv/shared/app.conf etc/app.conf none bind,create=file,ro 0 0'

    def with_custom_line(self,line):
        self.saved['deployment']['custom_lxc']=[line]
        config=self.configs[115]+line.encode()+b'\n'
        self.configs[115]=config;self.restore_config=self.base_config+line.encode()+b'\n'
        self.saved['observed'].update(config=config.decode(),config_sha256=transaction.sha(config))
        instances.write(instances.location(self.root,115),self.saved)

    def test_a_raw_lxc_line_added_in_proxmox_survives_the_update_and_its_recovery(self):
        for line in (self.TMPFS_LINE,self.FILE_LINE):
            for failure in (None,'fail_install','fail_after_reuse'):
                with self.subTest(line=line,failure=failure):
                    self.setUp();self.with_custom_line(line)
                    if failure:
                        setattr(self,failure,True)
                        with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
                        transaction.recover(self.root,self.journal())
                        self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')
                    else:
                        self.apply()
                        self.assertEqual(json.loads(self.journal().read_text())['phase'],'committed')
                    self.assertIn(line,self.configs[115].decode().splitlines())
                    saved=instances.read(self.root,115)
                    self.assertEqual(saved['status'],'installed')
                    self.assertEqual(saved['deployment']['custom_lxc'],[line])
                    self.assert_retained()

    # Disks on storages other than the one of the root disk.
    SPREAD=(b'mp0: tank:subvol-115-disk-5,mp=/data,backup=1,size=2G\n'
            b'mp1: other:subvol-115-disk-6,mp=/scratch,backup=0,size=1536M\n')

    def with_spread_volumes(self):
        config=self.base_config+self.SPREAD
        self.configs[115]=config;self.restore_config=config
        # The backed-up disk of a failed attempt is removed once the backup is
        # restored; the one left out of backups is given back.
        self.data['other:subvol-115-disk-6']='scratch data'
        self.backed_up={'/data':'backed up data'}
        self.saved['deployment']['mounts']=[
            {'type':'managed-volume','source':'tank','size_gb':2,'container_path':'/data','backup':True,'read_only':False},
            {'type':'managed-volume','source':'other','size_gb':1,'container_path':'/scratch','backup':False,'read_only':False}]
        self.saved['observed'].update(config=config.decode(),config_sha256=transaction.sha(config))
        instances.write(instances.location(self.root,115),self.saved)

    def test_the_recovery_restores_each_disk_on_the_storage_it_had(self):
        for failure in ('fail_install','fail_after_reuse'):
            with self.subTest(failure=failure):
                self.setUp();self.with_spread_volumes();setattr(self,failure,True)
                with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
                transaction.recover(self.root,self.journal())
                restore,=self.restores
                given=dict(zip(restore[4::2],restore[5::2]))
                self.assertEqual(given['--rootfs'],'local-zfs:8')
                self.assertEqual(given['--mp0'],'tank:2,mp=/data,backup=1')
                self.assertEqual(given['--mp1'],'other:1.5,mp=/scratch,backup=0')
                restored=transaction.mounts(self.configs[115])
                self.assertTrue(restored['/data']['volume'].startswith('tank:'))
                self.assertEqual(self.data[restored['/data']['volume']],'backed up data')
                # The volume left out of backups is the original one, on its storage.
                self.assertTrue(restored['/scratch']['volume'].startswith('other:'))
                self.assertEqual(self.data[restored['/scratch']['volume']],'scratch data')
                self.assertEqual(json.loads(self.journal().read_text())['phase'],'rolled-back')
                saved=instances.read(self.root,115)
                self.assertEqual([m['source'] for m in saved['deployment']['mounts']],['tank','other'])
                self.assertNotIn(900,self.configs)

    def test_a_journal_without_disk_sizes_restores_on_the_storage_of_the_root_disk(self):
        self.fail_install=True
        with self.assertRaisesRegex(RuntimeError,'installer failed'):self.apply()
        journal=self.journal();state=json.loads(journal.read_text())
        state['before_config']=state['before_config'].replace(',size=8G','')
        instances.write(journal,state)
        transaction.recover(self.root,journal)
        restore,=self.restores
        self.assertEqual(restore[4:],('--force','1','--storage','local-zfs'))
        self.assertEqual(json.loads(journal.read_text())['phase'],'rolled-back')

    def test_an_operation_without_room_to_restore_its_backup_is_refused_before_stopping(self):
        self.with_spread_volumes()
        self.df+=b'mp0 tank:subvol-115-disk-5 2.0G 1.5G 0.5G 75.0 /data\n'
        for free,refused in ((b'1000000',True),(b'4000000',False)):
            with self.subTest(free=free):
                self.pvesm+=b'tank zfspool active 10000000 9000000 '+free+b' 90.00%\n'
                original=dict(self.configs)
                if refused:
                    with self.assertRaisesRegex(ValueError,'no room on this storage.*tank. Needed: 1.5 GB. Free: 977 MB'):
                        self.apply()
                    transaction.stop.assert_not_called()
                    transaction.verified_backup.assert_not_called()
                    self.assertEqual(self.configs,original)
                    self.assertFalse(instances.read(self.root,115).get('pending_transaction'))
                else:
                    self.apply()
                    self.assertEqual(json.loads(self.journal().read_text())['phase'],'committed')

    def test_recovery_keeps_the_storages_the_disks_had_before_the_operation(self):
        # The record still names the storage a disk had before it was moved in Proxmox.
        self.with_spread_volumes()
        self.saved['deployment']['mounts'][0]['source']='old'
        self.saved['deployment']['rootfs']['storage']='old-root'
        state={'record':self.saved,'before_config':self.configs[115].decode()}
        restored=self.configs[115].replace(b'tank:subvol-115-disk-5',b'tank:subvol-115-disk-9')
        record=transaction.restored_storages(state['record'],restored,state['before_config'])
        self.assertEqual([m['source'] for m in record['deployment']['mounts']],['tank','other'])
        self.assertEqual(record['deployment']['rootfs'],{'storage':'local-zfs','size_gb':8})
        self.assertEqual(self.saved['deployment']['mounts'][0]['source'],'old')
        # Elsewhere than before the operation, nothing is taken.
        moved=restored.replace(b'tank:subvol-115-disk-9',b'local-zfs:subvol-115-disk-9')
        self.assertEqual(transaction.restored_storages(state['record'],moved,state['before_config'])
                         ['deployment']['mounts'][0]['source'],'old')
        self.saved['deployment']['rootfs']['storage']='local-zfs'
        self.assertIs(transaction.restored_storages(state['record'],moved,state['before_config']),self.saved)


class RestoreArgumentTests(unittest.TestCase):
    def test_each_disk_is_restored_on_its_storage_with_its_options(self):
        config=('arch: amd64\nrootfs: local-lvm:vm-1-disk-0,size=8G,mountoptions=noatime\n'
                'mp0: tank:subvol-1-disk-1,mp=/data,backup=1,size=20G\nmp1: /srv/media,mp=/media\n'
                'mp2: other:vm-1-disk-2,mp=/cache,backup=0,size=100M,replicate=0\n')
        self.assertEqual(transaction.restore_volumes(config),
                         ['--rootfs','local-lvm:8,mountoptions=noatime','--mp0','tank:20,mp=/data,backup=1',
                          '--mp1','/srv/media,mp=/media','--mp2','other:0.09765625,mp=/cache,backup=0,replicate=0'])

    def test_a_configuration_that_does_not_say_where_each_disk_was_gives_no_arguments(self):
        for config in (None,'','rootfs: local-lvm:vm-1-disk-0\n',
                       'rootfs: local-lvm:vm-1-disk-0,size=8G\nmp0: tank:subvol-1-disk-1,mp=/data,backup=1\n'):
            with self.subTest(config=config):
                self.assertEqual(transaction.restore_volumes(config),[])

    def test_sizes_are_whole_mib_in_gib(self):
        for value,size in (('8G','8'),('1T','1024'),('1536M','1.5'),('8388608K','8'),('0','0'),
                           ('1.5G','1.5'),('1000K','0.0009765625'),('',None),('8X',None)):
            with self.subTest(value=value):
                self.assertEqual(transaction.restore_size(value),size)

    def room(self,pvesm,df,config):
        def run(*args):
            if args==('pvesm','status'):return pvesm
            if args[:2]==('pct','df'):return df
            raise AssertionError(args)
        with patch.object(transaction,'run',side_effect=run),patch.object(transaction,'log') as log:
            transaction.check_restore_room(115,config)
        return log

    HEADER=b'Name Type Status Total Used Available %\n'

    def test_a_thick_lvm_needs_the_full_size_of_each_disk(self):
        config=b'rootfs: thick:vm-115-disk-0,size=8G\nmp0: thick:vm-115-disk-1,mp=/data,backup=0,size=2G\n'
        df=b'MP Volume Size Used Avail Use% Path\nrootfs thick:vm-115-disk-0 8.0G 1.0G 7.0G 12.5 /\n'
        with self.assertRaisesRegex(ValueError,'thick. Needed: 10.0 GB'):
            self.room(self.HEADER+b'thick lvm active 20971520 10485760 9437184 50.00%\n',df,config)
        self.room(self.HEADER+b'thick lvm active 20971520 0 10485760 0.00%\n',df,config)

    def test_the_root_disk_and_volumes_out_of_backups_need_no_room_on_a_thin_storage(self):
        config=b'rootfs: thin:vm-115-disk-0,size=8G\nmp0: thin:vm-115-disk-1,mp=/data,backup=0,size=2G\n'
        df=(b'MP Volume Size Used Avail Use% Path\nrootfs thin:vm-115-disk-0 8.0G 6.0G 2.0G 75.0 /\n'
            b'mp0 thin:vm-115-disk-1 2.0G 1.9G 0.1G 95.0 /data\n')
        self.room(self.HEADER+b'thin lvmthin active 20971520 20000000 1024 99.99%\n',df,config)

    def test_an_amount_below_one_gb_is_shown_in_mb(self):
        config=b'rootfs: thick:vm-115-disk-0,size=300M\n'
        df=b'MP Volume Size Used Avail Use% Path\nrootfs thick:vm-115-disk-0 300M 10M 290M 3.3 /\n'
        with self.assertRaisesRegex(ValueError,'thick. Needed: 300 MB. Free: 200 MB.$'):
            self.room(self.HEADER+b'thick lvm active 20971520 10485760 204800 50.00%\n',df,config)

    def test_containers_restored_together_add_up_on_a_storage(self):
        configs={115:b'rootfs: thick:vm-115-disk-0,size=4G\n',116:b'rootfs: thick:vm-116-disk-0,size=4G\n'}
        def run(*args):
            if args==('pvesm','status'):return self.HEADER+b'thick lvm active 20971520 0 6291456 0.00%\n'
            if args[:2]==('pct','df'):return b'MP Volume Size Used Avail Use% Path\n'
            raise AssertionError(args)
        with patch.object(transaction,'run',side_effect=run),patch.object(transaction,'log'):
            transaction.check_restore_room(115,configs[115])
            with self.assertRaisesRegex(ValueError,'thick. Needed: 8.0 GB. Free: 6.0 GB'):
                transaction.check_restore_rooms(configs)

    def test_a_storage_that_cannot_be_read_is_not_checked(self):
        config=b'rootfs: thin:vm-115-disk-0,size=8G\nmp0: gone:vm-115-disk-1,mp=/data,backup=1,size=2G\n'
        df=b'MP Volume Size Used Avail Use% Path\nmp0 gone:vm-115-disk-1 2.0G 1.9G 0.1G 95.0 /data\n'
        self.room(self.HEADER+b'gone dir inactive 0 0 0 0.00%\n',df,config)
        def failing(*args):raise RuntimeError('pvesm failed with exit code 2')
        with patch.object(transaction,'run',side_effect=failing),patch.object(transaction,'log') as log:
            transaction.check_restore_room(115,config)
        self.assertIn('not checked',log.call_args.args[0])

class StartAtBootTests(unittest.TestCase):
    def test_only_the_start_at_boot_of_the_current_settings_may_differ(self):
        before=b'arch: amd64\nonboot: 1\nmemory: 512\n[snap]\nonboot: 1\n'
        state={'before_config':before.decode(),'start_at_boot_held':True}
        self.assertTrue(transaction.as_found(state,before))
        self.assertTrue(transaction.as_found(state,b'arch: amd64\nonboot: 0\nmemory: 512\n[snap]\nonboot: 1\n'))
        self.assertTrue(transaction.as_found(state,b'arch: amd64\nmemory: 512\n[snap]\nonboot: 1\n'))
        self.assertFalse(transaction.as_found(state,b'arch: amd64\nonboot: 0\nmemory: 1024\n[snap]\nonboot: 1\n'))
        self.assertFalse(transaction.as_found(state,b'arch: amd64\nonboot: 1\nmemory: 512\n[snap]\nonboot: 0\n'))
        self.assertFalse(transaction.as_found({**state,'container_removed':True},before))
        self.assertFalse(transaction.as_found({'before_config':before.decode()},
                                              b'arch: amd64\nonboot: 0\nmemory: 512\n[snap]\nonboot: 1\n'))


class AutomaticRecoveryGuardTests(unittest.TestCase):
    def test_committed_rolled_back_and_coordinated_journals_are_not_recovered(self):
        for state in ({'phase':'committed'}, {'phase':'rolled-back'},
                      {'phase':'installing-candidate','coordinated':True}):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)/'instances'; journal=Path(directory)/'journal.json'
                journal.write_text(json.dumps(state))
                with patch.object(transaction,'recover') as recover:
                    self.assertFalse(transaction.recover_failed_update(root,journal))
                recover.assert_not_called()

    def test_missing_and_malformed_journals_leave_recovery_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'instances'; journal=Path(directory)/'journal.json'
            with patch.object(transaction,'recover') as recover, patch.object(transaction,'log'):
                self.assertFalse(transaction.recover_failed_update(root,journal))
                journal.write_text('{')
                self.assertFalse(transaction.recover_failed_update(root,journal))
            recover.assert_not_called()

    def test_a_busy_registry_does_not_start_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'instances'; journal=Path(directory)/'journal.json'
            # A journal that would be recovered if the registry were free.
            journal.write_text(json.dumps({'phase':'installing-candidate','vmid':101,'before_config':'unchanged'}))
            with patch.object(instances,'locked',side_effect=BlockingIOError('busy')) as locked, \
                    patch.object(transaction,'run',return_value=b'unchanged') as run, \
                    patch.object(transaction,'recover') as recover, patch.object(transaction,'log'):
                self.assertFalse(transaction.recover_failed_update(root,journal))
                self.assertFalse(transaction.recover_untouched(root,journal))
            recover.assert_not_called()
            run.assert_not_called()
            # Both recoveries wait a short hold out instead of giving up at once.
            self.assertEqual(locked.call_args_list,[unittest.mock.call(root,timeout=instances.OPERATION_WAIT)]*2)


if __name__=='__main__':unittest.main()
