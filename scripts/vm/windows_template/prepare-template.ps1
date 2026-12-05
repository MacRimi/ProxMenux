# ==========================================================
# ProxMenux - Prepare this Windows installation as a template
# ==========================================================
# Run it once, as an administrator, when Windows is installed and set up as
# every clone should start. It installs the VirtIO drivers and the QEMU guest
# agent, installs and configures Cloudbase-Init, and runs Sysprep, which shuts
# the machine down. ProxMenux then turns the stopped machine into a template:
# each clone gets its name, password, network and SSH keys from the
# Cloud-Init settings of Proxmox VE.
# ==========================================================

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$here = $PSScriptRoot
$log = Join-Path $env:SystemRoot 'Temp\proxmenux-template.log'
Start-Transcript -Path $log -Append | Out-Null

function Step([string]$text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Note([string]$text) { Write-Host "    $text" }
function Fail([string]$text) {
    Write-Host "`nERROR: $text" -ForegroundColor Red
    Write-Host "Log: $log"
    Stop-Transcript | Out-Null
    exit 1
}

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Fail 'Run ProxMenux-Template.cmd as an administrator.'
}

$settings = Get-Content -Raw -Path (Join-Path $here 'settings.json') | ConvertFrom-Json
$user = [string]$settings.username
if ($user -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,19}$') { Fail "Invalid user name in settings.json: $user" }

$os = Get-CimInstance Win32_OperatingSystem
$desktop = $os.ProductType -eq 1
# Names of the built-in Administrator and Administrators group in this language.
$adminAccount = Get-CimInstance Win32_UserAccount -Filter "LocalAccount=True" | Where-Object { $_.SID -match '-500$' } | Select-Object -First 1
$adminsGroup = (New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544').Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
Note "$($os.Caption), build $($os.BuildNumber)"
Note "Administrator: $($adminAccount.Name) - Administrators group: $adminsGroup - user of the clones: $user"

# ----------------------------------------------------------
Step 'VirtIO drivers and QEMU guest agent'
$virtio = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -and (Test-Path (Join-Path $_.Root 'virtio-win-guest-tools.exe')) } | Select-Object -First 1
if ($virtio) {
    $tools = Join-Path $virtio.Root 'virtio-win-guest-tools.exe'
    $run = Start-Process -FilePath $tools -ArgumentList '/install', '/quiet', '/norestart' -Wait -PassThru
    if ($run.ExitCode -notin 0, 1638, 1641, 3010) { Fail "The VirtIO guest tools ended with code $($run.ExitCode)." }
    Note "Installed from $($virtio.Root)"
} else {
    Note 'The VirtIO disc is not mounted: the drivers and the guest agent are left as they are.'
}

# ----------------------------------------------------------
Step 'Cloudbase-Init'
$msi = Get-ChildItem -Path $here -Filter 'CloudbaseInitSetup*.msi' | Select-Object -First 1
if (-not $msi) { Fail 'The Cloudbase-Init installer is missing from this disc.' }
$signature = Get-AuthenticodeSignature -FilePath $msi.FullName
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Cloudbase Solutions') {
    Fail "The Cloudbase-Init installer is not signed by Cloudbase Solutions ($($signature.Status))."
}
$service = Get-CimInstance Win32_Service -Filter "Name='cloudbase-init'"
if ($service) {
    # A second run, after fixing whatever stopped the first: it is installed.
    Note 'Already installed'
} else {
    $installLog = Join-Path $env:SystemRoot 'Temp\cloudbase-init-install.log'
    $arguments = @('/i', "`"$($msi.FullName)`"", '/qn', '/norestart', '/l*v', "`"$installLog`"",
                   'RUN_SERVICE_AS_LOCAL_SYSTEM=1', 'LOGGINGSERIALPORTNAME=COM1', "USERNAME=$user",
                   "USERGROUPS=`"$adminsGroup`"", 'INJECTMETADATAPASSWORD=TRUE')
    $run = Start-Process -FilePath msiexec.exe -ArgumentList $arguments -Wait -PassThru
    if ($run.ExitCode -notin 0, 3010) { Fail "The Cloudbase-Init installer ended with code $($run.ExitCode) (log: $installLog)." }
}
$service = Get-CimInstance Win32_Service -Filter "Name='cloudbase-init'"
if (-not $service -or $service.PathName -notmatch '([A-Za-z]:\\[^"]*?)\\bin\\') { Fail 'The cloudbase-init service is not installed.' }
$root = $Matches[1]
$conf = Join-Path $root 'conf'
Note "Installed in $root"
# It runs at the first boot of each clone, not now.
Stop-Service -Name cloudbase-init -ErrorAction SilentlyContinue
# Windows restarts between the passes of its first boot after Sysprep, and a
# service already running applies the user and password during that restart.
# It starts from SetupComplete.cmd instead, which Windows runs once setup ends.
& sc.exe config cloudbase-init start= demand | Out-Null
$scripts = Join-Path $env:SystemRoot 'Setup\Scripts'
New-Item -ItemType Directory -Force -Path $scripts | Out-Null
$complete = Join-Path $scripts 'SetupComplete.cmd'
$lines = @('rem ProxMenux: Cloudbase-Init starts once Windows setup has ended.',
           'sc.exe config cloudbase-init start= auto', 'net start cloudbase-init')
$current = if (Test-Path $complete) { @(Get-Content -Path $complete) } else { @() }
if ($current -notcontains $lines[0]) {
    [IO.File]::WriteAllLines($complete, [string[]]($current + $lines))
}

$common = @"
[DEFAULT]
username=$user
groups=$adminsGroup
inject_user_password=true
first_logon_behaviour=no
rename_admin_user=true
config_drive_raw_hhd=true
config_drive_cdrom=true
config_drive_vfat=true
bsdtar_path=$root\bin\bsdtar.exe
mtools_path=$root\bin\
verbose=true
debug=true
logdir=$root\log\
default_log_levels=comtypes=INFO,suds=INFO,iso8601=WARN,requests=WARN
logging_serial_port_settings=COM1,115200,N,8
mtu_use_dhcp_config=true
ntp_use_dhcp_config=true
local_scripts_path=$root\LocalScripts\
check_latest_version=false
metadata_services=cloudbaseinit.metadata.services.configdrive.ConfigDriveService
"@
$main = $common + @"

logfile=cloudbase-init.log
plugins=cloudbaseinit.plugins.common.mtu.MTUPlugin,cloudbaseinit.plugins.windows.ntpclient.NTPClientPlugin,cloudbaseinit.plugins.common.sethostname.SetHostNamePlugin,cloudbaseinit.plugins.windows.createuser.CreateUserPlugin,cloudbaseinit.plugins.common.networkconfig.NetworkConfigPlugin,cloudbaseinit.plugins.common.sshpublickeys.SetUserSSHPublicKeysPlugin,cloudbaseinit.plugins.windows.extendvolumes.ExtendVolumesPlugin,cloudbaseinit.plugins.common.userdata.UserDataPlugin,cloudbaseinit.plugins.common.setuserpassword.SetUserPasswordPlugin,cloudbaseinit.plugins.common.localscripts.LocalScriptsPlugin
allow_reboot=true
"@
$unattend = $common + @"

logfile=cloudbase-init-unattend.log
plugins=cloudbaseinit.plugins.common.mtu.MTUPlugin,cloudbaseinit.plugins.common.sethostname.SetHostNamePlugin,cloudbaseinit.plugins.windows.extendvolumes.ExtendVolumesPlugin
allow_reboot=false
stop_service_on_exit=false
"@
$ascii = New-Object System.Text.UTF8Encoding $false
[IO.File]::WriteAllText((Join-Path $conf 'cloudbase-init.conf'), $main, $ascii)
[IO.File]::WriteAllText((Join-Path $conf 'cloudbase-init-unattend.conf'), $unattend, $ascii)
Note 'Configured for the Cloud-Init drive of Proxmox VE'

# ----------------------------------------------------------
Step 'Sysprep answer file'
$answer = Join-Path $conf 'Unattend.xml'
if (-not (Test-Path $answer)) { Fail "Unattend.xml is missing from $conf." }
if ($desktop) {
    # Windows editions other than Server need an enabled administrator for the
    # first boot after Sysprep; Cloudbase-Init renames it to the user above.
    [xml]$xml = Get-Content -Raw -Path $answer
    $ns = New-Object Xml.XmlNamespaceManager $xml.NameTable
    $ns.AddNamespace('u', 'urn:schemas-microsoft-com:unattend')
    $list = $xml.SelectSingleNode("//u:settings[@pass='specialize']/u:component[@name='Microsoft-Windows-Deployment']/u:RunSynchronous", $ns)
    if (-not $list) { Fail 'Unattend.xml has no RunSynchronous list in the specialize pass.' }
    $enable = "net user `"$($adminAccount.Name)`" /active:yes"
    if (-not ($list.SelectNodes('u:RunSynchronousCommand/u:Path', $ns) | Where-Object { $_.InnerText -eq $enable })) {
        foreach ($order in $list.SelectNodes('u:RunSynchronousCommand/u:Order', $ns)) { $order.InnerText = [string]([int]$order.InnerText + 1) }
        $command = $xml.CreateElement('RunSynchronousCommand', 'urn:schemas-microsoft-com:unattend')
        $command.SetAttribute('action', 'http://schemas.microsoft.com/WMIConfig/2002/State', 'add') | Out-Null
        foreach ($pair in @(@('Order', '1'), @('Path', $enable), @('Description', 'Enable the administrator'), @('WillReboot', 'Never'))) {
            $node = $xml.CreateElement($pair[0], 'urn:schemas-microsoft-com:unattend')
            $node.InnerText = $pair[1]
            $command.AppendChild($node) | Out-Null
        }
        $list.PrependChild($command) | Out-Null
        $xml.Save($answer)
    }
    Note "The administrator is enabled at the first boot of each clone"
    # Sysprep stops on this package in Windows 11.
    Get-AppxPackage -AllUsers -Name Microsoft.OneDriveSync -ErrorAction SilentlyContinue | Remove-AppxPackage -AllUsers -ErrorAction SilentlyContinue
}
# The template does not keep the password it was installed with.
$random = -join ((48..57) + (65..90) + (97..122) + (33, 35, 37, 42, 45, 61, 63) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
& net.exe user "$($adminAccount.Name)" "$random" | Out-Null
if ($LASTEXITCODE -ne 0) { Fail 'The password of the administrator could not be replaced.' }
Note 'The administrator password is now random; each clone sets its own'

# Plugin results of this machine are not passed on to the clones.
Get-ChildItem -Path 'HKLM:\SOFTWARE\Cloudbase Solutions\Cloudbase-Init' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Get-ChildItem -Path (Join-Path $root 'log') -File -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

# ----------------------------------------------------------
Step 'Sysprep'
Note 'Windows is generalized and shuts down. Then turn the machine into a template from ProxMenux.'
Stop-Transcript | Out-Null
$sysprep = Join-Path $env:SystemRoot 'System32\Sysprep\sysprep.exe'
$panther = Join-Path $env:SystemRoot 'System32\Sysprep\Panther'
$actions = Join-Path $panther 'setupact.log'
for ($attempt = 1; $attempt -le 3; $attempt++) {
    $seen = @(Get-Content -Path $actions -ErrorAction SilentlyContinue).Count
    # Run from the folder of the answer file: its path has spaces.
    Start-Process -FilePath $sysprep -WorkingDirectory $conf -ArgumentList '/generalize', '/oobe', '/shutdown', '/quiet', '/unattend:Unattend.xml' -Wait
    Start-Sleep -Seconds 30
    # Still running: Sysprep stopped. An app updated for one user only, as
    # Microsoft Edge often is, is the usual reason: it is removed and Sysprep
    # runs again.
    $blocking = @(Get-Content -Path $actions -ErrorAction SilentlyContinue | Select-Object -Skip $seen |
        Select-String -Pattern 'Package (\S+) was installed for a user, but not provisioned' |
        ForEach-Object { $_.Matches[0].Groups[1].Value } | Sort-Object -Unique)
    if (-not $blocking) { break }
    foreach ($package in $blocking) {
        Write-Host "    Removing $package, installed for one user only"
        Remove-AppxPackage -Package $package -AllUsers -ErrorAction SilentlyContinue
    }
}
Write-Host "`nSysprep did not shut Windows down. Its errors:" -ForegroundColor Red
Get-Content -Path (Join-Path $panther 'setuperr.log') -Tail 20 -ErrorAction SilentlyContinue
exit 1
