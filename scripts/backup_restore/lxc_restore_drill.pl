#!/usr/bin/perl

# ==========================================================
# ProxMenux - Local LXC restore drill
# ==========================================================
# Author      : Jonatan Castro
# GitHub      : github.com/jcastro
# Maintainer  : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# Last Updated: 29/12/2026
# ==========================================================
# Description:
# Restore a trusted, deliberately marked Debian lab backup into an unused
# local CT ID. Boot only on request. Check ownership inside the native
# PVE worker before starting, stopping or deleting the temporary CT.
# ==========================================================

package RestoreDrill;
use strict;
use warnings;
use Digest::SHA qw(sha256_hex);
use Fcntl qw(O_RDONLY O_NOFOLLOW O_NONBLOCK);
use File::Temp qw(tempdir);
use FindBin qw($Bin);
use Getopt::Long qw(GetOptions);

our @ISA;
my $usage = <<'HELP';
Usage: lxc_restore_drill.pl --trusted-lab --archive FILE.tar.zst --sha256 HEX
       --vmid UNUSED_ID --storage LOCAL_ZFS_OR_LVMTHIN [--boot]
Or replace --archive and --sha256 with --pbs STORE:backup/ct/ID/TIMESTAMP
   --guest-uid SOURCE_UID (protected PBS snapshot, root.pxar).
Only for your own synthetic, unprivileged Debian LXC with /root/pmx-lab
containing "pmx-lab" and a newline. No NICs, extra mounts or devices.
Creates and removes a temporary CT. --boot executes the restored OS.
HELP

sub profile {
    my ($raw) = @_;
    my %values;
    for my $line (split /\n/, $raw) {
        next unless length $line;
        die "Unsupported or repeated LXC setting\n"
            unless $line =~ /\A(arch|cores|hostname|memory|meta|onboot|ostype|rootfs|swap|unprivileged): ([^\r\n]+)\z/
                && !exists $values{$1};
        $values{$1} = $2;
    }
    die "Expected an unprivileged Debian lab LXC with guest identity\n"
        unless ($values{unprivileged} // '') eq '1' && ($values{ostype} // '') eq 'debian'
            && ($values{meta} // '') =~ /(?:^|,)uid=([a-z2-7]{20})(?:,|$)/;
    $values{uid} = $1;
    die "Expected a small managed root volume\n"
        unless ($values{rootfs} // '') =~ m{\A[\w.-]+:(?:subvol|vm)-([1-9]\d{2,8})-disk-\d+,size=([1-4])G\z};
    @values{qw(owner size)} = ($1, $2);
    return \%values;
}

sub snapshot {
    my ($archive, $digest, $dir) = @_;
    sysopen(my $input, $archive, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "Cannot open archive: $!\n";
    my @s = stat($input);
    die "Use a regular, root-owned backup up to 1 GiB\n"
        unless @s && -f $input && !$s[4] && !($s[2] & 0022) && $s[7] <= 1024**3;
    my $copy = "$dir/backup.tar.zst";
    open(my $out, '>:raw', $copy) or die "Cannot stage archive: $!\n";
    my $hash = Digest::SHA->new(256);
    my $total = 0;
    while (1) {
        my $n = read($input, my $buffer, 1024**2);
        die "Cannot read archive\n" unless defined $n;
        last unless $n;
        die "Archive grew during staging\n" if ($total += $n) > $s[7];
        $hash->add($buffer);
        print {$out} $buffer or die "Cannot stage archive\n";
    }
    close $out or die "Cannot finish staging archive\n";
    die "Archive checksum mismatch\n" unless $hash->hexdigest eq $digest;
    return $copy;
}

sub local_source {
    my ($archive, $checksum, $dir) = @_;
    my $copy = snapshot($archive, $checksum, $dir);
    my ($raw, $config) = PVE::Storage::extract_vzdump_config_tar($copy, qr!(\./etc/vzdump/(pct|vps)\.conf)$!);
    die "Expected native LXC configuration\n" unless $config eq './etc/vzdump/pct.conf';
    my $source = profile($raw);
    for my $member ('./etc/vzdump/pct.fw', './root/pmx-lab') {
        open(my $proof, '-|', 'tar', '-xOf', $copy, '--', $member) or die "Cannot read lab marker\n";
        my $length = read($proof, my $value, 9);
        die "Expected the lab marker and an empty pct.fw\n"
            unless close($proof) && defined($length) && $value eq ($member =~ /pct[.]fw$/ ? '' : "pmx-lab\n");
    }
    return ($copy, $source);
}

sub pbs_inventory {
    my ($volid, $volumes) = @_;
    my @matches = grep { $_->{volid} eq $volid } @$volumes;
    die "Expected one protected PBS container backup without failed verification\n"
        unless @matches == 1 && $matches[0]->{protected} && $matches[0]->{format} eq 'pbs-ct'
            && $matches[0]->{size} > 1 && $matches[0]->{size} <= 5 * 1024**3
            && (!exists $matches[0]->{verification} || ($matches[0]->{verification}->{state} // '') eq 'ok');
    return $matches[0];
}

sub pbs_source {
    my ($volid, $uid, $dir) = @_;
    require PVE::PBSClient;
    require MIME::Base64;
    my $cfg = PVE::Storage::config();
    my ($store, $name) = PVE::Storage::parse_volume_id($volid);
    my $scfg = PVE::Storage::storage_check_enabled($cfg, $store);
    die "Expected PBS storage\n" unless $scfg->{type} eq 'pbs';
    my (undef, $snap, $owner) = PVE::Storage::parse_volname($cfg, $volid);
    pbs_inventory($volid, PVE::Storage::volume_list($cfg, $store, $owner, 'backup'));
    my $source = profile(PVE::Storage::extract_vzdump_config($cfg, $volid));
    die "PBS source VMID or UID mismatch\n" unless $source->{owner} eq $owner && $source->{uid} eq $uid;
    my $client = PVE::PBSClient->new($scfg, $store);
    my $rows = $client->file_restore_list($snap, '/root.pxar.didx/root', 0, {timeout => 10});
    my $marker = 'root.pxar.didx/root/pmx-lab';
    my @matches = grep { MIME::Base64::decode_base64($_->{filepath}) eq $marker } @$rows;
    die "Expected a regular PBS lab marker\n"
        unless @matches == 1 && $matches[0]->{type} eq 'f' && $matches[0]->{size} == 8;
    # file_restore_extract unlinks its output path. Keep a private descriptor.
    open(my $fh, '+>:raw', "$dir/marker") or die "Cannot stage marker\n";
    $client->file_restore_extract("$dir/marker", $snap, "/$marker", 0, 0);
    my $value;
    die "Invalid PBS lab marker\n" unless read($fh, $value, 9) == 8 && $value eq "pmx-lab\n";
    return ($volid, $source);
}

sub restored_guard {
    my ($actual, $source, $id, $hostname, $storage) = @_;
    my $guest = profile($actual);
    die "Cannot confirm ownership of CT $id, leaving it untouched\n"
        unless $guest->{hostname} eq $hostname && $guest->{owner} eq $id && $guest->{uid} ne $source->{uid}
        && $guest->{rootfs} =~ /^\Q$storage\E:/ && $guest->{onboot} eq '0';
    return { id => $id, identity => { digest => sha256_hex($actual) },
             volume => (split /,/, $guest->{rootfs})[0] };
}

# A later restore can reuse the same VMID, volume name and even the exact
# configuration bytes. Pin this guest's generation, not the cluster-wide one.
sub pin_restored {
    my ($source, $id, $hostname, $storage) = @_;
    return PVE::LXC::Config->lock_config($id, sub {
        my $root = $PlainLxcRemoval::CFS_ROOT;
        my $start = PlainLxcRemoval::read_json("$root/.version")->{starttime};
        my $guest = PlainLxcRemoval::read_json("$root/.vmlist")->{ids}->{$id} // {};
        open(my $fh, '<:raw', PVE::LXC::Config->config_file($id)) or die "Local LXC config unavailable\n";
        my @file = stat($fh);
        my $guard = restored_guard(PlainLxcRemoval::read_bytes($fh), $source, $id, $hostname, $storage);
        $guard->{identity}->{generation} = [$start, $guest->{version}];
        $guard->{identity}->{file} = [@file[0, 1, 9, 10]];
        die "Cannot confirm identity of CT $id. Inspect manually.\n"
            unless PlainLxcRemoval::valid_target($id, $guard->{identity}) && $start && $guest->{version};
        assert_owned($guard);
        die "Unexpected running CT $id. Inspect manually.\n" if PVE::LXC::check_running($id);
        return $guard;
    });
}

sub check_reservations {
    my ($id) = @_;
    die "Target belongs to OCI or HA\n" if -e "/usr/local/share/proxmenux/oci/instances/$id"
        || PVE::HA::Config::service_is_configured("ct:$id");
    # Native deletion also removes grants. Never consume a reserved guest ID.
    open(my $acl, '<', '/etc/pve/user.cfg') or die "Cannot check guest permissions\n";
    while (<$acl>) {
        die "Target has access or pool assignments\n"
            if m{^acl:[^:]*:/vms/$id(?:[:/])} || /^pool:[^:]*:[^:]*:(?:[^:]*,)?$id(?:,|:)/;
    }
}

sub assert_owned {
    my ($guard) = @_;
    my $id = $guard->{id};
    check_reservations($id);
    PlainLxcRemoval::check_identity($guard->{identity}, PVE::INotify::nodename(), $id);
    die "Unexpected firewall rules\n" if -s "$PlainLxcRemoval::CFS_ROOT/firewall/$id.fw";
    die "Root volume changed\n" unless PlainLxcRemoval::root_volume_exists($guard->{id}, $guard->{volume});
}

# Like PlainLxcRemoval, run the last check under PVE's reentrant config
# lock in the worker itself. Never use a force or purge option.
sub fork_worker {
    my ($self, $type, $id, $user, $worker, @args) = @_;
    my $guard = $self->{drill};
    return $self->SUPER::fork_worker($type, $id, $user, $worker, @args) unless $guard;
    die "Unexpected PVE action\n" unless $type eq $guard->{action} && $id eq $guard->{id}
        && $user eq 'root@pam' && !$args[0];
    my ($upid, $status) = $self->SUPER::fork_worker($type, $id, $user, sub {
        my ($task) = @_;
        local $self->{drill};
        PVE::LXC::Config->lock_config($id, sub {
            assert_owned($guard);
            $worker->($task);
        });
    }, @args);
    die "$type failed, inspect the native task log\n" if !defined($status) || $status;
    return $upid;
}

sub action {
    my ($guard, $type) = @_;
    assert_owned($guard);
    my $env = PVE::RPCEnvironment::get();
    local $env->{drill} = { %$guard, action => $type };
    my $params = { node => PVE::INotify::nodename(), vmid => $guard->{id} };
    return PVE::API2::LXC::Status->vm_start($params) if $type eq 'vzstart';
    return PVE::API2::LXC::Status->vm_stop($params) if $type eq 'vzstop';
    return PVE::API2::LXC->destroy_vm($params) if $type eq 'vzdestroy';
    die "Unknown operation\n";
}

sub probe {
    my ($guard) = @_;
    my $id = $guard->{id};
    PVE::LXC::Config->lock_config($id, sub {
        assert_owned($guard);
        PVE::Tools::run_command(['lxc-attach', '-n', $id, '--clear-env', '--', '/bin/sh', '-ec',
            'test "$(cat /root/pmx-lab)" = pmx-lab
             test "$(echo /sys/class/net/*/ifindex)" = /sys/class/net/lo/ifindex
             test -s /etc/os-release
             for attempt in $(seq 1 30); do
                 systemctl is-active --quiet multi-user.target 2>/dev/null && exit 0
                 sleep 1
             done
             exit 1'],
            timeout => 40);
    });
}

sub main {
    my ($archive, $checksum, $id, $storage, $trusted, $boot, $help, $pbs, $uid);
    Getopt::Long::Configure(qw(no_auto_abbrev no_ignore_case));
    GetOptions('pbs=s' => \$pbs, 'guest-uid=s' => \$uid, 'archive=s' => \$archive, 'sha256=s' => \$checksum, 'storage=s' => \$storage,
        'vmid=s' => \$id, 'trusted-lab' => \$trusted, 'boot' => \$boot, 'help' => \$help) or die $usage;
    if ($help) { print $usage; return; }
    die $usage unless $trusted && !@ARGV && ($id // '') =~ /\A[1-9][0-9]{2,8}\z/
        && ($storage // '') =~ /\A[A-Za-z][A-Za-z0-9_.-]{0,62}\z/
        && (defined($pbs)
            ? (!defined($archive) && !defined($checksum) && ($uid // '') =~ /\A[a-z2-7]{20}\z/
               && $pbs =~ m{\A[A-Za-z][A-Za-z0-9_.-]{0,62}:backup/ct/[1-9]\d{2,8}/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\z})
            : (!defined($uid) && ($checksum // '') =~ /\A[0-9a-f]{64}\z/ && ($archive // '') =~ m{\A/.*\.tar\.zst\z}));
    die "Run as root on a standalone PVE lab host\n" if $> || -e '/etc/pve/corosync.conf';
    $ENV{PATH} = '/usr/sbin:/usr/bin:/sbin:/bin';
    require PVE::API2::LXC;
    require PVE::API2::LXC::Status;
    require PVE::RPCEnvironment;
    require PVE::Storage;
    require "$Bin/../lxc/PlainLxcRemoval.pm";
    @ISA = ('PVE::RPCEnvironment');
    RestoreDrill->setup_default_cli_env();
    my $node = PVE::INotify::nodename();
    my $scfg = PVE::Storage::storage_check_enabled(PVE::Storage::config(), $storage, $node);
    die "Expected local ZFS or LVM-thin\n" if $scfg->{shared} || $scfg->{type} !~ /^(zfspool|lvmthin)$/;
    die "Target ID is already in use\n" if PVE::Cluster::get_vmlist()->{ids}->{$id}
        || -e "/etc/pve/firewall/$id.fw";
    check_reservations($id);
    my $disks = PVE::Storage::vdisk_list(PVE::Storage::config(), $storage, $id)->{$storage};
    die "Expected a spare VMID with no disks on target storage\n" unless ref($disks) eq 'ARRAY' && !@$disks;
    my $dir = tempdir('pmx-restore-XXXXXXXX', DIR => '/var/tmp', CLEANUP => 1);
    my ($copy, $source) = defined($pbs)
        ? pbs_source($pbs, $uid, $dir)
        : local_source($archive, $checksum, $dir);
    die "Never use the source VMID\n" if $source->{owner} eq $id;
    my $hostname = 'pmx-drill-' . substr(sha256_hex($dir), 0, 20);
    # Repeat the check immediately before creation. pct restore without
    # --force reserves a free VMID under the native configuration lock.
    check_reservations($id);
    print "Restoring lab CT $id ($hostname)\n";
    system('pct', 'restore', $id, $copy, '--unique', 1, '--unprivileged', 1, '--onboot', 0,
        '--start', 0, '--hostname', $hostname, '--cores', 1, '--memory', 256, '--swap', 0,
        '--rootfs', "$storage:$source->{size}") == 0 or die "Restore failed. Inspect CT $id manually.\n";
    # From here an interruption goes through the same cleanup as a failure.
    local @SIG{qw(INT TERM HUP)} = (sub { die "Interrupted\n" }) x 3;
    my $guard = eval { pin_restored($source, $id, $hostname, $storage) }
        or die "CT $id ($hostname) was restored but not removed. Inspect it manually: $@";
    my $ok = eval {
        if ($boot) {
            action($guard, 'vzstart');
            probe($guard);
        }
        1;
    };
    my $failure = $@;
    eval {
        action($guard, 'vzstop') if $boot && PVE::LXC::check_running($id);
        action($guard, 'vzdestroy');
        die "Residual disk or CT\n" if -e "/etc/pve/lxc/$id.conf"
            || PlainLxcRemoval::root_volume_exists($id, $guard->{volume});
        1;
    } or die "Check CT $id ($hostname) manually. Cleanup unconfirmed: $@";
    die $failure unless $ok;
    print $boot ? "Restore, isolated boot, marker and cleanup verified\n" : "Restore and cleanup verified (no boot)\n";
}

main() unless caller;
1;
