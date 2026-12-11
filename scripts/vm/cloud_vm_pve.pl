#!/usr/bin/perl

# ==========================================================
# ProxMenux - Virtual machines from official cloud images
# ==========================================================
# Author      : MacRimi
# Copyright   : (c) 2026 MacRimi & contributors
# License     : (GPL-3.0) (https://github.com/MacRimi/ProxMenux/blob/main/LICENSE)
# Version     : 1.0
# ==========================================================
# Description:
# Native PVE adapter for the creation of a virtual machine from a cloud
# image: it downloads the image to an import storage with its checksum,
# creates the machine, resizes its disk, turns it into a template or starts
# it, and removes the downloaded image. It dispatches the local PVE API
# handlers with JSON on stdin and returns the UPID of each native task, so
# no secret travels in a process argument or an environment variable.
# ==========================================================
use strict;
use warnings;
use Fcntl qw(F_SETFD FD_CLOEXEC);
use JSON::PP qw(decode_json encode_json);
use POSIX qw(dup dup2);

open(my $null, '>', '/dev/null') or exit 1;
my $response_fd = dup(1);
open(my $response, '>&=', $response_fd) or exit 1;
fcntl($response, F_SETFD, FD_CLOEXEC) or exit 1;
dup2(fileno($null), 1);
dup2(fileno($null), 2);

my $storage_id = qr/[A-Za-z][A-Za-z0-9_.-]{0,63}/;
my $marker = qr/\AProxMenux request [a-f0-9]{32}\z/;
my $vmid_re = qr/\A[1-9][0-9]{2,8}\z/;
my $import_file = qr/proxmenux-[a-f0-9]{12}-[a-z0-9][a-z0-9.-]{0,40}\.qcow2/;
my $disk_key = qr/(?:scsi(?:[0-9]|[12][0-9]|30)|virtio(?:[0-9]|1[0-5])|sata[0-5]|ide[0-3])/;
my $hostname = qr/[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?/;
my $ipv4 = qr/(?:(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})\.){3}(?:25[0-5]|2[0-4][0-9]|1?[0-9]{1,2})/;
my $prepared_tag = 'cloudbase-init';

sub handle {
    my ($method, $path, $params) = @_;
    my $uri = {};
    my ($handler, $info) = PVE::API2->find_handler($method, $path, $uri);
    die unless $handler && $info;
    return $handler->handle($info, { %$params, %$uri });
}

sub keys_are {
    my ($params, @names) = @_;
    return join(',', sort keys %$params) eq join(',', sort @names);
}

# The machine this request created: its description is still the request
# marker and nothing holds its configuration.
sub owned_config {
    my ($vmid, $description) = @_;
    require PVE::QemuConfig;
    my $config = PVE::QemuConfig->load_config($vmid);
    my $current = $config->{description} // '';
    die unless $current eq $description || $current eq "$description\n";
    die if $config->{lock};
    return $config;
}

sub tags_of {
    my ($config) = @_;
    return grep { length } split(/[;, ]+/, $config->{tags} // '');
}

# A Windows machine prepared as a template: Windows, tagged, not a template
# yet and not held by another operation.
sub prepared_config {
    my ($vmid) = @_;
    require PVE::QemuConfig;
    my $config = PVE::QemuConfig->load_config($vmid);
    die if PVE::QemuConfig->is_template($config) || $config->{lock};
    die unless ($config->{ostype} // '') =~ /\Awin/ && grep { $_ eq $prepared_tag } tags_of($config);
    return $config;
}

sub dispatch {
    my ($request) = @_;
    die unless $> == 0 && ref($request) eq 'HASH' && keys_are($request, qw(action node params));
    my ($action, $node, $params) = @$request{qw(action node params)};
    die unless defined($node) && $node =~ /\A[A-Za-z0-9-]{1,63}\z/ && ref($params) eq 'HASH';
    require PVE::INotify;
    die unless $node eq PVE::INotify::nodename();
    require PVE::RPCEnvironment;
    require PVE::API2;
    PVE::INotify::inotify_init();
    # The CLI RPC mode waits in the handler and can lose the UPID on a
    # timeout: the asynchronous worker mode of the local API returns it.
    my $rpcenv = PVE::RPCEnvironment->init('priv', atfork => sub {
        close($response) if defined(fileno($response));
    });
    $rpcenv->init_request();
    $rpcenv->set_user('root@pam');
    my $prefix = "/nodes/$node";
    my $vmid = $params->{vmid} // '';

    if ($action eq 'content') {
        # Adds one content type to a directory storage that lacks it.
        die unless keys_are($params, qw(storage content))
            && $params->{storage} =~ /\A$storage_id\z/ && $params->{content} =~ /\A(?:import|snippets)\z/;
        require PVE::Storage;
        my $cfg = PVE::Storage::config();
        my $scfg = $cfg->{ids}->{$params->{storage}} // die;
        die unless ($scfg->{type} // '') eq 'dir';
        my %content = %{ $scfg->{content} // {} };
        return 0 if $content{$params->{content}};
        $content{$params->{content}} = 1;
        handle('PUT', "/storage/$params->{storage}",
            { content => join(',', sort keys %content), digest => $cfg->{digest} });
        return 1;
    }
    if ($action eq 'download') {
        die unless keys_are($params, qw(storage filename url checksum algorithm))
            && $params->{storage} =~ /\A$storage_id\z/ && $params->{filename} =~ /\A$import_file\z/
            && $params->{url} =~ m{\Ahttps://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/[A-Za-z0-9._~/%+-]*\z}
            && $params->{algorithm} =~ /\A(?:sha256|sha512)\z/
            && $params->{checksum} =~ ($params->{algorithm} eq 'sha256' ? qr/\A[a-f0-9]{64}\z/ : qr/\A[a-f0-9]{128}\z/);
        return handle('POST', "$prefix/storage/$params->{storage}/download-url", {
            content => 'import', filename => $params->{filename}, url => $params->{url},
            checksum => $params->{checksum}, 'checksum-algorithm' => $params->{algorithm},
            'verify-certificates' => 1 });
    }
    if ($action eq 'create') {
        my %allowed = map { $_ => 1 } qw(vmid name ostype cores memory cpu net0 serial0 scsihw agent tags
            scsi0 ide2 scsi1 boot ciuser cipassword sshkeys ipconfig0 nameserver cicustom description
            onboot bios efidisk0);
        die if grep { !$allowed{$_} } keys %$params;
        die unless $vmid =~ $vmid_re && ($params->{description} // '') =~ $marker
            && ($params->{scsi0} // '') =~ m{\A$storage_id:0,import-from=$storage_id:import/$import_file,discard=on,iothread=1\z}
            && ($params->{name} // '') =~ /\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\z/
            && ($params->{tags} // '') =~ /\A[a-z0-9][a-z0-9_.+-]{0,63}(?:;[a-z0-9][a-z0-9_.+-]{0,63}){0,7}\z/
            && (!exists($params->{cicustom}) || $params->{cicustom} =~ m{\Avendor=$storage_id:snippets/proxmenux-(?:qemu-guest-agent(?:-ssh-password)?|ssh-password)\.yaml\z})
            && (!exists($params->{cipassword}) || $params->{cipassword} =~ m{\A\$6\$[A-Za-z0-9./]{1,16}\$[A-Za-z0-9./]{86}\z});
        require PVE::Cluster;
        die if PVE::Cluster::get_vmlist()->{ids}->{$vmid};
        return handle('POST', "$prefix/qemu", $params);
    }
    if ($action eq 'resize') {
        die unless (keys_are($params, qw(vmid description size)) || keys_are($params, qw(vmid description size disk)))
            && $vmid =~ $vmid_re && $params->{description} =~ $marker && $params->{size} =~ /\A[1-9][0-9]{0,4}G\z/
            && ($params->{disk} // 'scsi0') =~ /\A$disk_key\z/;
        owned_config($vmid, $params->{description});
        return handle('PUT', "$prefix/qemu/$vmid/resize", { disk => $params->{disk} // 'scsi0', size => $params->{size} });
    }
    if ($action eq 'clone') {
        # A full clone of a template into a new machine named by the request.
        die unless keys_are($params, qw(template vmid name storage description))
            && $vmid =~ $vmid_re && ($params->{template} // '') =~ $vmid_re && $params->{description} =~ $marker
            && $params->{name} =~ /\A$hostname\z/ && $params->{storage} =~ /\A$storage_id\z/;
        require PVE::Cluster;
        require PVE::QemuConfig;
        die if PVE::Cluster::get_vmlist()->{ids}->{$vmid};
        die unless PVE::QemuConfig->is_template(PVE::QemuConfig->load_config($params->{template}));
        return handle('POST', "$prefix/qemu/$params->{template}/clone", { newid => $vmid, name => $params->{name},
            full => 1, storage => $params->{storage}, description => $params->{description} });
    }
    if ($action eq 'configure') {
        # The clone this request made takes its resources, network and cloud-init settings.
        my @names = qw(vmid description cores memory onboot bridge vlan ipconfig0 ciuser nameserver sshkeys);
        die unless keys_are($params, @names) || keys_are($params, @names, 'cipassword');
        die unless $vmid =~ $vmid_re && $params->{description} =~ $marker
            && $params->{cores} =~ /\A[1-9][0-9]{0,2}\z/ && $params->{memory} =~ /\A[1-9][0-9]{2,6}\z/
            && $params->{onboot} =~ /\A[01]\z/ && $params->{bridge} =~ /\A[A-Za-z][A-Za-z0-9_.-]{0,14}\z/
            && $params->{vlan} =~ /\A(?:0|[1-9][0-9]{0,3})\z/ && $params->{vlan} <= 4094
            && $params->{ipconfig0} =~ m{\Aip=(?:dhcp|$ipv4/(?:[0-9]|[12][0-9]|3[0-2]),gw=$ipv4)\z}
            && $params->{ciuser} =~ /\A[A-Za-z0-9_][A-Za-z0-9._-]{0,31}\z/
            && $params->{nameserver} =~ /\A(?:$ipv4(?: $ipv4){0,2})?\z/
            && $params->{sshkeys} =~ /\A[A-Za-z0-9%._~+-]{0,40000}\z/;
        my $config = owned_config($vmid, $params->{description});
        my $windows = ($config->{ostype} // '') =~ /\Awin/;
        if (exists $params->{cipassword}) {
            # Cloud-init takes a hash; Cloudbase-Init the password itself.
            die unless $windows ? ($params->{cipassword} =~ /\A[^\x00-\x1f\x7f]{8,256}\z/)
                : ($params->{cipassword} =~ m{\A\$6\$[A-Za-z0-9./]{1,16}\$[A-Za-z0-9./]{86}\z});
        }
        my $net = $config->{net0} // die;
        $net =~ s/(\A|,)bridge=[^,]*/$1bridge=$params->{bridge}/ or die;
        $net =~ s/,tag=[0-9]+//g;
        $net .= ",tag=$params->{vlan}" if $params->{vlan};
        my %update = (cores => $params->{cores}, memory => $params->{memory}, onboot => $params->{onboot},
            net0 => $net, ipconfig0 => $params->{ipconfig0}, ciuser => $params->{ciuser}, digest => $config->{digest});
        my @delete;
        foreach my $name (qw(nameserver sshkeys cipassword)) {
            if (defined($params->{$name}) && length($params->{$name})) {
                $update{$name} = $params->{$name};
            } elsif (exists $config->{$name}) {
                push @delete, $name;
            }
        }
        $update{delete} = join(',', @delete) if @delete;
        handle('PUT', "$prefix/qemu/$vmid/config", \%update);
        return 1;
    }
    if ($action eq 'prepare_template') {
        # A prepared Windows machine, stopped after Sysprep: its discs go, a
        # cloud-init drive takes their place, and it boots from its disk.
        die unless keys_are($params, qw(vmid digest remove cloudinit storage disk)) && $vmid =~ $vmid_re
            && $params->{digest} =~ /\A[a-f0-9]{40}\z/ && ref($params->{remove}) eq 'ARRAY'
            && !grep({ !defined($_) || ref($_) || $_ !~ /\A$disk_key\z/ } @{ $params->{remove} })
            && $params->{cloudinit} =~ /\A(?:ide[0-3]|sata5)\z/ && $params->{storage} =~ /\A$storage_id\z/
            && $params->{disk} =~ /\A$disk_key\z/;
        require PVE::QemuConfig;
        return PVE::QemuConfig->lock_config($vmid, sub {
            my $config = prepared_config($vmid);
            die unless ($config->{digest} // '') eq $params->{digest};
            die unless (handle('GET', "$prefix/qemu/$vmid/status/current", {})->{status} // '') eq 'stopped';
            die if grep { ($config->{$_} // '') !~ /media=cdrom/ } @{ $params->{remove} };
            die unless ($config->{$params->{disk}} // '') =~ /\A\Q$params->{storage}\E:/
                && $config->{$params->{disk}} !~ /media=cdrom/;
            my @delete = grep { $_ ne $params->{cloudinit} } @{ $params->{remove} };
            # A Cloud-Init drive already in that slot stays as it is.
            my $present = ($config->{$params->{cloudinit}} // '') =~ /(?:^|[:\/])(?:vm|base)-[0-9]+-cloudinit/;
            handle('PUT', "$prefix/qemu/$vmid/config", { (@delete ? (delete => join(',', @delete)) : ()),
                ($present ? () : ($params->{cloudinit} => "$params->{storage}:cloudinit")),
                boot => "order=$params->{disk}", digest => $config->{digest} });
            return 1;
        });
    }
    if ($action eq 'template_prepared') {
        die unless keys_are($params, qw(vmid)) && $vmid =~ $vmid_re;
        my $config = prepared_config($vmid);
        die unless grep { ($config->{$_} // '') =~ /cloudinit/ && $_ =~ /\A$disk_key\z/ } keys %$config;
        return handle('POST', "$prefix/qemu/$vmid/template", {});
    }
    if ($action eq 'remove_tools_iso') {
        # The disc ProxMenux built to prepare this machine, once no machine uses it.
        die unless keys_are($params, qw(vmid volume)) && $vmid =~ $vmid_re
            && $params->{volume} eq "local:iso/proxmenux-windows-template-$vmid.iso";
        require PVE::QemuConfig;
        my $config = PVE::QemuConfig->load_config($vmid);
        die if grep { ($config->{$_} // '') =~ /\Q$params->{volume}\E/ } keys %$config;
        return handle('DELETE', "$prefix/storage/local/content/$params->{volume}", {});
    }
    if ($action eq 'untag_prepared') {
        die unless keys_are($params, qw(vmid)) && $vmid =~ $vmid_re;
        require PVE::QemuConfig;
        return PVE::QemuConfig->lock_config($vmid, sub {
            my $config = PVE::QemuConfig->load_config($vmid);
            die unless PVE::QemuConfig->is_template($config);
            my @tags = grep { $_ ne $prepared_tag } tags_of($config);
            handle('PUT', "$prefix/qemu/$vmid/config", { (@tags ? (tags => join(';', @tags)) : (delete => 'tags')),
                digest => $config->{digest} });
            return 1;
        });
    }
    if ($action eq 'template' || $action eq 'start') {
        die unless keys_are($params, qw(vmid description)) && $vmid =~ $vmid_re && $params->{description} =~ $marker;
        owned_config($vmid, $params->{description});
        return handle('POST', "$prefix/qemu/$vmid/template", {}) if $action eq 'template';
        return handle('POST', "$prefix/qemu/$vmid/status/start", {});
    }
    if ($action eq 'remove_import') {
        die unless keys_are($params, qw(volume)) && $params->{volume} =~ m{\A$storage_id:import/$import_file\z};
        my ($storage) = split(/:/, $params->{volume}, 2);
        return handle('DELETE', "$prefix/storage/$storage/content/$params->{volume}", {});
    }
    if ($action eq 'notes') {
        # The machine this request created takes its Notes in place of the
        # request marker, and only while the marker is still all they say.
        die unless keys_are($params, qw(vmid description notes)) && $vmid =~ $vmid_re
            && $params->{description} =~ $marker && !ref($params->{notes}) && length($params->{notes}) <= 8192
            && $params->{notes} !~ /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/;
        require PVE::QemuConfig;
        return PVE::QemuConfig->lock_config($vmid, sub {
            my $config = PVE::QemuConfig->load_config($vmid);
            my $description = $config->{description} // '';
            return 0 unless $description eq $params->{description} || $description eq "$params->{description}\n";
            handle('PUT', "$prefix/qemu/$vmid/config", { description => $params->{notes}, digest => $config->{digest} });
            return 1;
        });
    }
    die;
}

my $data = eval {
    my $raw = '';
    while (length($raw) <= 65536) {
        my $n = read(STDIN, my $chunk, 8192);
        die unless defined($n);
        last unless $n;
        $raw .= $chunk;
    }
    die if length($raw) > 65536;
    dispatch(decode_json($raw));
};
exit 1 if $@ || !defined($data);
print {$response} encode_json({ result => $data });
