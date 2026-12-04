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
        die unless keys_are($params, qw(vmid description size))
            && $vmid =~ $vmid_re && $params->{description} =~ $marker && $params->{size} =~ /\A[1-9][0-9]{0,4}G\z/;
        owned_config($vmid, $params->{description});
        return handle('PUT', "$prefix/qemu/$vmid/resize", { disk => 'scsi0', size => $params->{size} });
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
