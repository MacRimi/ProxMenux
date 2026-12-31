"""An addon of the Helper-Scripts runs where its catalog says it belongs: on
the Proxmox host, inside a container, or wherever the user chooses when it
can be both. Until this, every addon ran on the host."""

from pathlib import Path
import json
import os
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[3]
MENU = ROOT / "scripts/menus/menu_Helper_Scripts.sh"
PLAIN = ROOT / "scripts/menus/helper_plain_text.py"

# Only the functions under test are loaded, not the menu or its catalog.
PRELUDE = textwrap.dedent(f"""
    set -uo pipefail
    eval "$(sed -n '/^download_script() {{/,/^RETURN_TO_MAIN=false/p' '{MENU}' | sed '$d')"
    translate() {{ printf '%s' "$1"; }}
    clear() {{ :; }}
    dialog() {{ :; }}
    pmx_lxc_is_oci() {{ [[ "$1" == 100 ]]; }}
    MENU_HEIGHT=22; MENU_ROWS=14
""")


def bash(script):
    return subprocess.run(["bash", "-c", PRELUDE + textwrap.dedent(script)], capture_output=True, text=True)


class TargetChoiceTests(unittest.TestCase):
    def choice(self, kind, places):
        return bash(f'helper_target_choice {kind} "{places}"').stdout.strip()

    def test_an_addon_for_the_host_runs_on_the_host(self):
        self.assertEqual(self.choice("addon", "pve"), "host")

    def test_an_addon_for_containers_runs_in_one(self):
        self.assertEqual(self.choice("addon", "lxc vm"), "lxc")
        self.assertEqual(self.choice("addon", "lxc"), "lxc")

    def test_an_addon_for_both_asks_where(self):
        self.assertEqual(self.choice("addon", "pve vm lxc"), "ask")
        self.assertEqual(self.choice("addon", ""), "ask")

    def test_what_is_not_an_addon_runs_on_the_host(self):
        # A script that creates a container or a VM belongs on the host,
        # whatever the catalog lists for the application it installs.
        self.assertEqual(self.choice("lxc", "lxc"), "host")
        self.assertEqual(self.choice("vm", "vm"), "host")
        self.assertEqual(self.choice("pve", "pve"), "host")


class ContainerListTests(unittest.TestCase):
    def test_oci_containers_are_left_out_and_a_lock_is_shown(self):
        result = bash(r"""
            pct() { printf 'VMID Status Lock Name\n100 running chromium\n109 running ordinary\n110 stopped stopped-one\n112 stopped backup locked-one\n'; }
            helper_lxc_rows
        """)
        self.assertEqual(result.stdout,
                         "109\tordinary · running\n110\tstopped-one · stopped\n112\tlocked-one · stopped · backup\n")


class RunTests(unittest.TestCase):
    def test_the_script_runs_on_the_host_or_inside_the_container_chosen(self):
        result = bash(r"""
            curl() { printf 'printf on-host'; }
            pct() { [[ "$1" == exec && "$2" == 109 && "$3" == --keep-env && "$4" == 0 && "$5" == -- ]] && printf 'in-lxc:%s' "${*: -1}"; }
            HELPER_LXC_TARGET=''; download_script https://example.invalid/a; echo
            HELPER_LXC_TARGET=109; download_script https://example.invalid/a; echo
        """)
        self.assertEqual(result.stdout, "on-host\nin-lxc:printf on-host\n")

    def test_a_failed_or_empty_download_runs_nothing(self):
        result = bash(r"""
            bash() { echo RAN; }
            pct() { echo RAN; }
            HELPER_LXC_TARGET=109
            curl() { return 22; }; download_script https://example.invalid/a && echo UNEXPECTED
            curl() { printf '  \n'; }; download_script https://example.invalid/a && echo UNEXPECTED
            echo done
        """)
        self.assertEqual(result.stdout, "done\n")

    def test_cancelling_the_choice_leaves_no_target(self):
        result = bash(r"""
            dialog() { return 1; }
            select_helper_target Test ask && echo UNEXPECTED
            printf '[%s]\n' "$HELPER_LXC_TARGET"
        """)
        self.assertEqual(result.stdout, "[]\n")

    def test_the_host_needs_no_question(self):
        result = bash(r"""
            dialog() { echo ASKED; return 1; }
            select_helper_target Test host && printf 'ok[%s]\n' "$HELPER_LXC_TARGET"
        """)
        self.assertEqual(result.stdout, "ok[]\n")


class CatalogResultTests(unittest.TestCase):
    """Run the Monitor launcher and the menu with a synthetic catalog and no network."""

    def launch(self, answers, *, download=0, slug="sample"):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for path in (MENU, PLAIN, ROOT / "scripts/catalog/run_item.sh"):
                copy = root / path.relative_to(ROOT)
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.write_text(path.read_text().replace("/usr/local/share/proxmenux", folder)
                                .replace("/etc/pve/lxc", folder))
            (root / "109.conf").touch()
            (root / "scripts/menus/main_menu.sh").write_text('read -r next; echo "BACK:$next"')
            (root / "utils.sh").write_text(r"""
                load_language() { :; }
                initialize_cache() { :; }
                translate() { printf '%s' "$1"; }
                clear() { :; }
                msg_success() { echo PAUSE; }
                msg_error() { echo "ERROR $*"; }
                pmx_lxc_is_oci() { return 1; }
                curl() {
                    if [[ "${!#}" == */helpers_cache.json ]]; then echo "$CATALOG"; return; fi
                    echo "GET ${!#}" >&2
                    echo 'read -r status; echo "RAN $status"; exit "$status"'
                    return "$DOWNLOAD"
                }
                dialog() {
                    if [[ "$*" == *--msgbox* ]]; then echo "$*"; return; fi
                    local choice
                    read -r choice || return 255
                    case "$choice" in
                        ESC) return 255 ;;
                        CANCEL) return 1 ;;
                        YES) return 0 ;;
                        *) echo "$choice" >&2 ;;
                    esac
                }
                pct() {
                    case "$1" in
                        list) echo '109 stopped ordinary' ;;
                        status) echo 'status: stopped' ;;
                        start) echo START ;;
                        exec) [[ "$6" == sh ]] || { read -r status; echo "IN-LXC $status"; return "$status"; } ;;
                    esac
                }
            """)
            catalog = [dict(slug="sample", type="addon", name="Sample", has_arm=True,
                            categories=["test"], category_names=["Test"], execute_in=["lxc", "pve"],
                            script_url="https://example.invalid/GH", script_url_mirror="https://example.invalid/MR",
                            default_credentials={"username": "sample-user"})]
            env = dict(PATH=os.environ["PATH"], KIND="cs", ITEM=slug, CATALOG=json.dumps(catalog), DOWNLOAD=str(download))
            entry = "scripts/catalog/run_item.sh" if slug else MENU.relative_to(ROOT)
            return subprocess.run(["bash", str(root / entry)], env=env, text=True,
                                  capture_output=True, input=answers + "\n", timeout=10)

    def test_child_result_survives_the_pause_and_the_next_run(self):
        for source, status, lxc in (("GH", 23, False), ("MR", 7, True), ("GH", 0, False)):
            with self.subTest(source=source, status=status):
                target = "lxc\n109\nYES" if lxc else "host"
                result = self.launch(f"0_{source}\n{target}\n{status}\n")
                self.assertEqual(result.returncode, status, result)
                self.assertEqual(result.stderr.strip(), "GET https://example.invalid/" + source)
                self.assertIn("IN-LXC" if lxc else "RAN", result.stdout)
                self.assertEqual(result.stdout.count("PAUSE"), 1)
                self.assertEqual("sample-user" in result.stdout, status == 0)
                if status:
                    self.assertIn(f"exit code {status}", result.stdout)

    def test_no_success_or_extra_pause_on_failure_or_cancel(self):
        for choices in ("CANCEL", "ESC", "0_GH\nESC", "0_GH\nlxc\nCANCEL", "0_GH\nlxc\n109\nESC"):
            with self.subTest(choices=choices):
                result = self.launch(choices)
                self.assertEqual(result.returncode, 130, result)
                self.assertEqual((result.stdout, result.stderr), ("", ""))
        for result in (self.launch("0_GH\nhost", download=22), self.launch("", slug="missing")):
            self.assertEqual(result.returncode, 1, result)
            self.assertIn("Error:", result.stdout)
            self.assertNotRegex(result.stdout, "sample-user|RAN|PAUSE")

    def test_interactive_menu_can_retry_then_return_to_the_main_menu(self):
        run = self.launch("1\n1\n0_GH\nhost\n23\n\n1\n0_MR\nhost\n0\n\nESC\nnext", slug="")
        self.assertEqual(run.returncode, 0, run)
        self.assertIn("exit code 23", run.stdout)
        self.assertIn("RAN 0", run.stdout)
        self.assertEqual(run.stdout.count("sample-user"), 1)
        self.assertEqual(run.stdout.count("PAUSE"), 2)
        self.assertIn("BACK:next", run.stdout)


class PlainTextTests(unittest.TestCase):
    def test_html_becomes_text_and_commands_are_kept(self):
        result = subprocess.run(["python3", str(PLAIN)], capture_output=True, text=True,
                                input="<p>Run <code>ls -la &amp;&amp; pwd</code></p><ul><li>one</li><li>two</li></ul>")
        self.assertEqual(result.stdout, "Run ls -la && pwd\n\n• one\n\n• two")


if __name__ == "__main__":
    unittest.main()
