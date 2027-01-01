#!/usr/bin/env python3
"""Run only the independently qualified, host-independent fixtures.

No filesystem discovery widens this manifest. Run from the repository root;
Python and Node have separate CI jobs so either failure blocks the check.
"""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

PYTHON_FILES = (
    "tests/test_system_log_events.py",
    "tests/test_journal_forward.py",
    "tests/test_hardware_sysfs.py",
    "tests/test_host_update_jobs.py",
    "tests/test_host_update_platform.py",
    "tests/test_host_update_transport.py",
    "tests/test_host_update_shell.py",
    "tests/test_host_update_auth.py",
    "tests/test_repository_downstream.py",
    "tests/test_kernel_reboot.py",
    "tests/test_reboot_health_refresh.py",
    "tests/test_host_update_controls.py",
    "tests/test_host_update_packaging.py",
    "tests/test_offline_installer.py",
    "tests/test_offline_qualified_paths.py",
    "tests/test_host_update_version.py",
    "tests/test_lxc_update_jobs.py",
    "tests/test_oci_pipeline_status.py",
    "tests/test_post_install_i18n.py",
    "tests/test_remaining_cli_i18n.py",
    "tests/test_monitor_language.py",
    "AppImage/scripts/tests/test_pbs_i18n.py",
    "AppImage/scripts/tests/test_monitor_links_i18n.py",
    "AppImage/scripts/tests/test_monitor_links.py",
    "AppImage/scripts/tests/test_pve_mirror.py",
    "AppImage/scripts/tests/test_plugin_repos.py",
    "AppImage/scripts/tests/test_vital_signs.py",
    "AppImage/scripts/tests/test_guest_firewall.py",
    "AppImage/scripts/tests/test_firewall_switch_defaults.py",
    "AppImage/scripts/tests/test_local_app_icon_isolation.py",
    "AppImage/scripts/tests/test_local_app_icons.py",
    "AppImage/scripts/tests/test_docker_app_discovery.py",
    "AppImage/scripts/tests/test_native_app_discovery.py",
    "AppImage/scripts/tests/test_guest_probe_cost.py",
    "tests/test_audit_presentation.py",
    "tests/test_audit_safety_wording.py",
    "tests/test_audit_policy.py",
    "tests/test_audit_report.py",
    "tests/test_audit_api.py",
    "tests/test_audit_catalog.py",
    "tests/test_lxc_restore_drill.py",
    "tests/storage/test_nvme_status_message.py",
    "tests/test_fastfetch_config_generation.py",
    "tests/test_notification_active_payloads.py",
    "tests/test_proxmenux_update_flags.py",
    "tests/test_cli_release_header.py",
    "tests/test_monitor_release.py",
    "tests/test_guest_snapshots.py",
    "AppImage/scripts/tests/test_guest_audit_weekly.py",
    "AppImage/scripts/tests/test_guest_snapshot_delivery.py",
    "tests/test_security_health_notifications.py",
    "AppImage/scripts/tests/test_apprise_rich_messages.py",
    "AppImage/scripts/tests/test_notification_runtime_i18n.py",
    "AppImage/scripts/tests/test_auth_fail_every_attempt.py",
    "AppImage/scripts/tests/test_oom_diagnostics.py",
    "tests/test_email_digest_rows.py",
    "AppImage/scripts/tests/test_app_watch_copies.py",
    "AppImage/scripts/tests/test_catalog_architecture.py",
    "AppImage/scripts/tests/test_catalog_installed.py",
    "AppImage/scripts/tests/test_log_exclusions.py",
    "AppImage/scripts/tests/test_catalog_same_app.py",
    "AppImage/scripts/tests/test_catalog_script_details.py",
    "AppImage/scripts/tests/test_catalog_verification.py",
    "AppImage/scripts/tests/test_catalog_collections.py",
    "AppImage/scripts/tests/test_catalog_collections_routes.py",
    "AppImage/scripts/tests/test_lynis_origin.py",
    "AppImage/scripts/tests/test_snippets_storage_readonly.py",
    "AppImage/scripts/tests/test_cpu_temperature_cleanup.py",
    "AppImage/scripts/tests/test_health_persistence_recurrence.py",
    "AppImage/scripts/tests/test_monitor_plain_lxc.py",
    "AppImage/scripts/tests/test_oci_update_protection.py",
    "AppImage/scripts/tests/test_lxc_files.py",
    "AppImage/scripts/tests/test_lxc_remove.py",
    "AppImage/scripts/tests/test_monitor_listen.py",
    "AppImage/scripts/tests/test_http_server_gevent.py",
    "AppImage/scripts/tests/test_journal_context_no_shell.py",
    "AppImage/scripts/tests/test_notification_delivery_dedup.py",
    "AppImage/scripts/tests/test_notification_evidence.py",
    "AppImage/scripts/tests/test_kernel_trace_notifications.py",
    "AppImage/scripts/tests/test_ups_notification_budgets.py",
    "AppImage/scripts/tests/test_upsmon_client.py",
    "AppImage/scripts/tests/test_borg_destination_safety.py",
    "AppImage/scripts/tests/test_inspect_archive_safety.py",
    "AppImage/scripts/tests/test_backup_destination_admin.py",
    "AppImage/scripts/tests/test_host_updates_check.py",
    "AppImage/scripts/tests/test_secure_gateway_oci.py",
    "AppImage/scripts/tests/test_host_backup_log_paths.py",
    "AppImage/scripts/tests/test_intel_gpu_xe_and_sriov.py",
    "tests/test_intel_sriov_scripts.py",
    "tests/lxc_updates/test_app_observation.py",
    "tests/lxc_updates/test_check_only_job.py",
    "tests/lxc_updates/test_control_task_reservation.py",
    "tests/lxc_updates/test_docker_pr337_regressions.py",
    "tests/lxc_updates/test_docker_repo_digests.py",
    "tests/lxc_updates/test_download_update_guard.py",
    "tests/lxc_updates/test_observed_state.py",
    "tests/lxc_updates/test_stopped_registry_retention.py",
    "tests/lxc_updates/test_stopped_update_observation.py",
    "tests/lxc_updates/test_update_contract.py",
    "tests/lxc_updates/test_update_method_choice.py",
    "tests/lxc_updates/test_vm_control_task.py",
    "AppImage/scripts/tests/test_lxc_update_schedule.py",
    "AppImage/scripts/tests/test_lxc_change_probe.py",
    "AppImage/scripts/tests/test_vm_updates.py",
)
NODE_FILES = (
    "AppImage/tests/access-capabilities.cjs",
    "AppImage/tests/catalog-collections-async.cjs",
    "AppImage/tests/catalog-hidden-collections.cjs",
    "tests/test_host_update_ui.cjs",
    "tests/test_reboot_health_refresh.cjs",
    "tests/test_host_update_controls.cjs",
    "tests/test_reboot_recovery.cjs",
    "tests/test_proxmenux_version_row.cjs",
    "tests/test_monitor_self_update.cjs",
    "tests/test_lynis_report_controls.cjs",
    "tests/test_lxc_update_jobs.cjs",
    "tests/lxc_updates/test_lxc_remove_ui.cjs",
    "tests/lxc_updates/test_observed_state_ui.cjs",
    "tests/lxc_updates/test_update_status_ui.cjs",
    "tests/test_api_import_boundaries.cjs",
    "tests/test_api_errors.cjs",
    "tests/test_optimization_labels.cjs",
    "tests/test_optimization_source.cjs",
    "tests/lxc_updates/test_app_editor_errors.cjs",
    "tests/lxc_updates/test_scheduled_reason_i18n.cjs",
    "tests/test_oci_update_cancellation.cjs",
    "tests/test_oci_update_protection.cjs",
    "tests/test_catalog_installed_oci.cjs",
    "tests/test_catalog_verified.cjs",
    "tests/test_host_backup_messages.cjs",
    "tests/test_pbs_i18n.cjs",
    "tests/test_monitor_links_i18n.cjs",
    "tests/test_system_logs.cjs",
    "tests/test_monitor_language.cjs",
    "tests/lxc_updates/test_local_app_icons_ui.cjs",
    "tests/lxc_updates/test_docker_app_discovery_ui.cjs",
    "tests/lxc_updates/test_native_app_discovery_ui.cjs",
    "tests/lxc_updates/test_docker_delegated_ui.cjs",
    "tests/test_audit_diagnostic_document.cjs",
    "tests/test_lxc_jails.cjs",
    "tests/test_audit_policy.cjs",
    "tests/test_audit_presentation.cjs",
    "tests/test_audit_safety_wording.cjs",
    "tests/test_audit_summary.cjs",
    "tests/test_fail2ban_batch.cjs",
    "tests/test_backup_archives_empty.cjs",
    "tests/test_backup_destination_messages.cjs",
    "tests/test_borg_ssh_guidance.cjs",
    "tests/test_storage_messages.cjs",
    "tests/test_storage_cleanup.cjs",
    "tests/test_health_text.cjs",
    "tests/test_guest_snapshots.cjs",
    "tests/test_guest_image_os.cjs",
    "tests/lxc_updates/test_vm_control_ui.cjs",
    "tests/test_overview_chart_axis_gutters.cjs",
    "tests/test_lxc_terminal_prompt.cjs",
    "tests/test_terminal_keyboard.cjs",
    "tests/test_update_preferences.cjs",
    "tests/test_lxc_file_search.cjs",
    "tests/test_secure_gateway_setup_ui.cjs",
    "tests/test_gpu_switch_mode_sriov.cjs",
    "AppImage/tests/count-forms.cjs",
    "tests/test_lxc_check_times.cjs",
)

# unittest's CLI accepts a missing pattern as a successful zero-test run.
# Load the exact file in a fresh interpreter and reject zero tests and skips.
PYTHON_RUN = """import sys, unittest
folder, filename = sys.argv[1:]
suite = unittest.TestLoader().discover(start_dir=folder, pattern=filename)
count = suite.countTestCases()
if count == 0:
    raise SystemExit('No tests discovered: ' + folder + '/' + filename)
print('DISCOVERED=' + str(count), flush=True)
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.wasSuccessful() and result.testsRun == count and not result.skipped else 1)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", required=True, choices=("python", "node"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    files = PYTHON_FILES if args.lane == "python" else NODE_FILES
    if not files or Path.cwd().resolve() != root:
        parser.error("nonempty manifest and repository-root working directory required")
    for path in files:
        if not (root / path).is_file():
            print(f"Missing qualified test: {path}", file=sys.stderr)
            return 1
    if args.lane == "node" and not (root / "AppImage/node_modules/typescript").is_dir():
        print("Install the locked offline-node dependencies first", file=sys.stderr)
        return 1
    for path in files:
        print(f"RUN {path}", flush=True)
        if args.lane == "python":
            folder, filename = str(Path(path).parent), Path(path).name
            command = [sys.executable, "-I", "-B", "-c", PYTHON_RUN, folder, filename]
            with tempfile.TemporaryDirectory(prefix="qualified-offline-") as scratch:
                environment = os.environ.copy()
                environment["TMPDIR"] = scratch
                result = subprocess.run(command, cwd=root, env=environment, check=False)
        else:
            command = ["node", path]
            result = subprocess.run(command, cwd=root, env=os.environ.copy(), check=False)
        if result.returncode != 0:
            print(f"FAIL {path}: exit {result.returncode}", file=sys.stderr)
            return 1
        print(f"PASS {path}", flush=True)
    print(f"PASS {args.lane}: {len(files)} qualified files", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
