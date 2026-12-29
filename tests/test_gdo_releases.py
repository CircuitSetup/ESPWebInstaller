"""Exercise GDO version detection and publication without network or builds."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
BASH = (shutil.which("bash") if os.name != "nt" else
        str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"))
SECPLUS = "circuitsetup-gdo-default.yaml"
DRY = "circuitsetup-gdo-dry-contact.yaml"
SOURCE_REF = "a" * 40
RAW = "https://raw.githubusercontent.com/CircuitSetup"
DRY_URL = f"{RAW}/circuitsetup-esphome/master/{DRY}"
SECPLUS_URL = f"{RAW}/circuitsetup-esphome/master/circuitsetup-secplus-garage-door-opener.yaml"
LIBRARY_URL = f"{RAW}/gdolib/master/library.json"
COMPONENT_URL = f"{RAW}/circuitsetup-esphome/{SOURCE_REF}/components/secplus_gdo/__init__.py"
FETCH_STATE = 'fetch_config_source_state "$CONFIG" master'
UNAVAILABLE = (503, 22, "")
SOURCE = '''substitutions:
  project_version: "1.6.0"
external_components:
  - source: github://CircuitSetup/circuitsetup-esphome@master
packages:
  remote_package:
    ref: master
dashboard_import:
  package_import_url: github://CircuitSetup/circuitsetup-esphome/circuitsetup-secplus-garage-door-opener.yaml@master
esphome:
  platformio_options:
    lib_deps:
      - "gdolib=https://github.com/CircuitSetup/gdolib#v1.3.2"
'''


class GdoReleasesTest(unittest.TestCase):
    def shell(self, command, *, cwd=ROOT, **env):
        return subprocess.run(
            [BASH, "-c", 'set -euo pipefail; source "$REPO/scripts/configs.sh"; ' + command],
            cwd=cwd, text=True, capture_output=True,
            env={**os.environ, "REPO": ROOT.as_posix(), **env},
        )

    def fetch(self, command, responses, *, delays=(), **env):
        """Serve (HTTP status, curl exit, body) sequences across Bash subshells."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tmp = root / "tmp"
            tmp.mkdir()
            for url, attempts in responses.items():
                for index, (status, code, body) in enumerate(attempts):
                    reply = root / f"{Path(url).name}.{index}"
                    reply.write_bytes(f"{status} {code}\n{body}".encode())
            result = self.shell(r'''
curl() {
  local url="${!#}" output status code
  local file="$MOCK/${url##*/}" calls=()
  [[ " $* " == *" -fsSL "* && " $* " == *" --connect-timeout 5 "* &&
     " $* " == *" --max-time 15 "* && " $* " == *" -w %{http_code} "* &&
     " $* " != *" --retry"* ]] || { echo "Unexpected curl options: $*" >&2; return 97; }
  while [[ $# -gt 1 ]]; do
    if [[ $1 == -o ]]; then output=$2; fi
    shift
  done
  [[ ! -f "$file.calls" ]] || mapfile -t calls < "$file.calls"
  echo "$url" >> "$file.calls"
  { read -r status code; cat > "$output"; } < "$file.${#calls[@]}" || return 98
  printf '%s' "$status"
  return "$code"
}
sleep() { echo "$1" >> "$MOCK/delays"; }
''' + command, MOCK=root.as_posix(), TMPDIR=tmp.as_posix(), **env)
            self.assertEqual(list(tmp.iterdir()), [])
            sleeps = root / "delays"
            self.assertEqual(sleeps.read_text().splitlines() if sleeps.exists() else [],
                             [str(delay) for delay in delays], result.stderr)
            logs = list(root.glob("*.calls"))
            if result.returncode == 0:
                self.assertEqual(len(logs), len(responses))
            for calls in logs:
                urls = calls.read_text().splitlines()
                url = urls[0]
                self.assertIn(url, responses)
                self.assertEqual(urls, [url] * len(responses[url]), result.stderr)
            return result

    def state(self, config=SECPLUS, source=SOURCE, library="1.4.0", ref=SOURCE_REF):
        result = self.fetch(
            'printf "%s" "$SOURCE" | config_source_state "$CONFIG" "$SOURCE_REF"',
            {LIBRARY_URL: [(200, 0, json.dumps({"version": library}))]} if config == SECPLUS else {},
            CONFIG=config, SOURCE=source, SOURCE_REF=ref,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def fingerprint(self, config, state):
        result = self.shell('source_state_version "$CONFIG" "$STATE"',
                            CONFIG=config, STATE=json.dumps(state))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_yaml_edits_and_unrelated_commits_do_not_change_versions(self):
        old = self.state()
        new = self.state(source=SOURCE + "# edited without version bump\n", ref="b" * 40)
        self.assertEqual(self.fingerprint(SECPLUS, old), self.fingerprint(SECPLUS, new))

    def test_project_version_bump_changes_each_variant(self):
        for config in (SECPLUS, DRY):
            with self.subTest(config=config):
                old = self.state(config)
                new = self.state(config, source=SOURCE.replace('"1.6.0"', '"1.6.1"'))
                self.assertNotEqual(self.fingerprint(config, old), self.fingerprint(config, new))

    def test_gdolib_version_bump_changes_only_security_plus(self):
        for config, changed in ((SECPLUS, True), (DRY, False)):
            with self.subTest(config=config):
                old = self.state(config, library="1.4.0")
                new = self.state(config, library="1.4.1")
                self.assertEqual(self.fingerprint(config, old) != self.fingerprint(config, new), changed)

    def test_legacy_dry_contact_snapshot_does_not_force_a_release(self):
        self.assertEqual(self.fingerprint(DRY, "1.6.0"), self.fingerprint(DRY, self.state(DRY)))

    def test_energy_meter_snapshot_format_is_preserved(self):
        result = self.shell(
            'printf \'substitutions:\\n  version: "1.8"\\n\' | '
            'config_source_state 6chan_energy_meter_main_board.yaml master'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), "1.8")

    def test_missing_or_invalid_versions_fail(self):
        for source, library in (("substitutions:\n", "1.4.0"), (SOURCE, ""), (SOURCE, "garbage")):
            with self.subTest(source=source, library=library):
                result = self.fetch(
                    'printf "%s" "$SOURCE" | config_source_state "$CONFIG" "$SOURCE_REF"',
                    {LIBRARY_URL: [(200, 0, json.dumps({"version": library}))]},
                    CONFIG=SECPLUS, SOURCE=source, SOURCE_REF=SOURCE_REF,
                )
                self.assertNotEqual(result.returncode, 0)

    def test_upstream_failure_does_not_return_successful_state(self):
        result = self.fetch(FETCH_STATE, {SECPLUS_URL: [UNAVAILABLE] * 4}, delays=(1, 2, 4), CONFIG=SECPLUS)
        self.assertEqual(result.returncode, 22)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("invalid source version", result.stderr)
        for detail in (SECPLUS, SECPLUS_URL, "attempt 4/4", "curl exit 22", "HTTP 503"):
            self.assertIn(detail, result.stderr)

    def test_transient_http_errors_recover_without_polluting_state(self):
        for status in (408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                result = self.fetch(FETCH_STATE, {DRY_URL: [(status, 22, ""), (200, 0, SOURCE)]},
                                    delays=(1,), CONFIG=DRY)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"project_version": "1.6.0", "source_ref": "master"})
                for detail in (DRY_URL, "attempt 1/4", f"HTTP {status}", "Retrying"):
                    self.assertIn(detail, result.stderr)

    def test_transport_errors_recover_and_never_emit_partial_bodies(self):
        for code in (6, 7, 18, 28, 52, 55, 56):
            with self.subTest(code=code):
                failure = (200, code, SOURCE) if code == 18 else ("000", code, "")
                result = self.fetch('fetch_source_text yaml "$URL"', {DRY_URL: [failure, (200, 0, "complete\n")]},
                                    delays=(1,), URL=DRY_URL)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "complete\n")
                self.assertIn(f"curl exit {code}", result.stderr)

    def test_partial_yaml_with_valid_version_is_never_parsed(self):
        result = self.fetch(FETCH_STATE, {DRY_URL: [(200, 18, SOURCE)] * 4}, delays=(1, 2, 4), CONFIG=DRY)
        self.assertEqual(result.returncode, 18)
        self.assertEqual(result.stdout, "")
        self.assertIn("HTTP 200", result.stderr)
        self.assertNotIn("invalid source version", result.stderr)

    def test_permanent_errors_and_non_200_success_fail_immediately(self):
        for status, code in ((403, 22), (404, 22), (403, 28), ("000", 60), (503, 60), (206, 0)):
            with self.subTest(status=status, code=code):
                result = self.fetch(FETCH_STATE, {DRY_URL: [(status, code, SOURCE)]}, CONFIG=DRY)
                self.assertNotEqual(result.returncode, 0)
                if code:
                    self.assertEqual(result.returncode, code)
                self.assertEqual(result.stdout, "")
                self.assertIn(f"curl exit {code}", result.stderr)
                self.assertNotIn("invalid source version", result.stderr)

    def test_downloaded_yaml_still_requires_a_valid_version(self):
        for body in ("substitutions:\n", "project_version: invalid\n"):
            with self.subTest(body=body):
                result = self.fetch(FETCH_STATE, {DRY_URL: [(200, 0, body)]}, CONFIG=DRY)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn(f"Missing or invalid source version for {DRY}", result.stderr)
                self.assertNotIn("curl exit", result.stderr)

    def test_gdolib_has_its_own_retry_budget(self):
        result = self.fetch(FETCH_STATE, {
            SECPLUS_URL: [UNAVAILABLE, (200, 0, SOURCE)],
            LIBRARY_URL: [UNAVAILABLE] * 3 + [(200, 0, '{"version":"1.4.0"}')],
        }, delays=(1, 1, 2, 4), CONFIG=SECPLUS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "project_version": "1.6.0", "source_ref": "master", "gdolib_version": "1.4.0",
        })
        self.assertIn(LIBRARY_URL, result.stderr)

    def test_gdolib_fetch_failure_is_distinct_from_invalid_metadata(self):
        for body in ("", "{}", "bad json", '{"version":123}', '{"version":"1.4"}'):
            with self.subTest(body=body):
                result = self.fetch(FETCH_STATE, {
                    SECPLUS_URL: [(200, 0, SOURCE)], LIBRARY_URL: [(200, 0, body)],
                }, CONFIG=SECPLUS)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("Missing or invalid gdolib version", result.stderr)
                self.assertNotIn("curl exit", result.stderr)
        result = self.fetch(FETCH_STATE, {
            SECPLUS_URL: [(200, 0, SOURCE)], LIBRARY_URL: [("000", 28, "")] * 4,
        }, delays=(1, 2, 4), CONFIG=SECPLUS)
        self.assertEqual(result.returncode, 28)
        self.assertEqual(result.stdout, "")
        self.assertIn(LIBRARY_URL, result.stderr)
        self.assertNotIn("invalid gdolib version", result.stderr)

    def test_build_pins_source_commit_and_detected_library_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gdo.yaml"
            path.write_text(SOURCE, encoding="utf-8")
            result = self.fetch('prepare_gdo_config "$CONFIG_PATH" "$STATE"', {COMPONENT_URL: [(200, 0, "")]},
                                CONFIG_PATH=path.as_posix(), STATE=json.dumps(self.state()))
            self.assertEqual(result.returncode, 0, result.stderr)
            config = path.read_text(encoding="utf-8")
            self.assertIn(f"circuitsetup-esphome@{SOURCE_REF}", config)
            self.assertIn(f"ref: {SOURCE_REF}", config)
            self.assertIn("gdolib#v1.4.0", config)
            self.assertNotIn("gdolib#v1.3.2", config)
            self.assertIn("circuitsetup-secplus-garage-door-opener.yaml@master", config)

    def test_build_accepts_component_managed_gdolib(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gdo.yaml"
            path.write_text(SOURCE.split("esphome:")[0], encoding="utf-8")
            result = self.fetch(
                'prepare_gdo_config "$CONFIG_PATH" "$STATE"',
                {COMPONENT_URL: [(200, 0, 'GDOLIB_REPOSITORY = "https://github.com/CircuitSetup/gdolib#v1.4.0"\n')]},
                CONFIG_PATH=path.as_posix(), STATE=json.dumps(self.state()),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            config = path.read_text(encoding="utf-8")
            self.assertIn(f"circuitsetup-esphome@{SOURCE_REF}", config)
            self.assertNotIn("lib_deps", config)
            self.assertIn("circuitsetup-secplus-garage-door-opener.yaml@master", config)

    def test_component_pin_must_match_detected_gdolib_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gdo.yaml"
            path.write_text(SOURCE, encoding="utf-8")
            result = self.fetch(
                'prepare_gdo_config "$CONFIG_PATH" "$STATE"',
                {COMPONENT_URL: [(200, 0, 'GDOLIB_REPOSITORY = "https://github.com/CircuitSetup/gdolib#v1.3.2"\n')]},
                CONFIG_PATH=path.as_posix(), STATE=json.dumps(self.state()),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("v1.3.2", result.stderr)
            self.assertIn("v1.4.0", result.stderr)

    def test_yaml_pin_cannot_mask_component_fetch_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gdo.yaml"
            path.write_text(SOURCE, encoding="utf-8")
            result = self.fetch(
                'prepare_gdo_config "$CONFIG_PATH" "$STATE"', {COMPONENT_URL: [UNAVAILABLE] * 4},
                delays=(1, 2, 4), CONFIG_PATH=path.as_posix(), STATE=json.dumps(self.state()),
            )
            self.assertEqual(result.returncode, 22)
            self.assertEqual(result.stdout, "")
            self.assertIn(COMPONENT_URL, result.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), SOURCE)

    def test_library_only_bump_gets_a_distinct_release_tag(self):
        tags = []
        for library in ("1.4.0", "1.4.1"):
            result = self.shell('gdo_release_tag "$CONFIG" 2026.10.1 "$STATE"',
                                CONFIG=SECPLUS, STATE=json.dumps(self.state(library=library)))
            self.assertEqual(result.returncode, 0, result.stderr)
            tags.append(result.stdout.strip())
        self.assertEqual(tags, [
            "circuitsetup-secplus-garage-door-opener-v1.6.0-esphome-v2026.10.1-gdolib-v1.4.0",
            "circuitsetup-secplus-garage-door-opener-v1.6.0-esphome-v2026.10.1-gdolib-v1.4.1",
        ])

    def test_workflow_selects_only_variants_with_version_changes(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build_esphome_firmware.yml").read_text())
        script = next(step["run"] for step in workflow["jobs"]["determine-build"]["steps"]
                      if step.get("id") == "set-files")
        for expression, value in {
            "${{ steps.esphome_version.outputs.version }}": "2026.10.1",
            "${{ github.event.inputs.force_build }}": "false",
            "${{ github.event.inputs.esphome_dev }}": "false",
        }.items():
            script = script.replace(expression, value)
        self.assertNotIn("${{", script)
        cases = [
            ("1.6.0", "1.4.0", "1.2", []),
            ("1.6.1", "1.4.0", "1.2", [SECPLUS]),
            ("1.6.0", "1.4.1", "1.2", [SECPLUS]),
            ("1.6.0", "1.4.0", "1.3", [DRY]),
            ("1.6.0", "1.4.0", None, None),
        ]
        for project, library, dry, expected in cases:
            with self.subTest(project=project, library=library, dry=dry), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "scripts").mkdir()
                shutil.copy(ROOT / "scripts/configs.sh", root / "scripts/configs.sh")
                (root / "firmware").mkdir()
                for config in (SECPLUS, DRY):
                    (root / "firmware" / f"{config[:-5]}-2026.10.1.bin").write_bytes(b"existing")
                (root / "manifests").mkdir()
                snapshot = root / "manifests/source_versions.json"
                snapshot.write_text(json.dumps({
                    SECPLUS: {"project_version": "1.6.0", "gdolib_version": "1.4.0", "source_ref": SOURCE_REF},
                    DRY: "1.2",
                }))
                output = root / "output.txt"
                before = snapshot.read_bytes()
                source = SOURCE.replace('"1.6.0"', f'"{project}"') + "\n# edited without version bump\n"
                dry_source = f'substitutions:\n  project_version: "{dry}"\n'
                result = self.fetch(script, {
                    SECPLUS_URL: [(200, 0, source)],
                    LIBRARY_URL: [(200, 0, json.dumps({"version": library}))],
                    DRY_URL: [UNAVAILABLE] * 4 if dry is None else [(200, 0, dry_source)],
                }, delays=(1, 2, 4) if dry is None else (), cwd=root,
                    FIRMWARE_FAMILY="gdo", GITHUB_OUTPUT=output.as_posix())
                if dry is None:
                    self.assertEqual(result.returncode, 22)
                    self.assertIn(DRY_URL, result.stderr)
                    self.assertNotIn("invalid source version", result.stderr)
                    self.assertFalse(output.exists())
                    self.assertEqual(snapshot.read_bytes(), before)
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(json.loads(outputs["files"]), expected)

    def release(self, *, exists="false", assets=None, create_status="0", expected_link=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "firmware").mkdir()
            binary = "circuitsetup-gdo-default-2026.10.1.bin"
            (root / "firmware" / binary).write_bytes(b"firmware")
            (root / "manifests").mkdir()
            snapshot = root / "manifests/source_versions.json"
            snapshot.write_text(json.dumps({SECPLUS: self.state()}), encoding="utf-8")
            manifest = root / "manifests/manifest_circuitsetup-gdo-default-2026.10.1.json"
            metadata = {"version": "2026.10.1", "builds": []}
            if not expected_link:
                metadata["release_url"] = "https://github.com/CircuitSetup/circuitsetup-esphome/releases/tag/stale"
            manifest.write_text(json.dumps(metadata), encoding="utf-8")
            before = snapshot.read_bytes()
            result = self.shell('''
gh() {
  case "$1 $2" in
    'api repos/CircuitSetup/circuitsetup-esphome/releases/tags/'*) [[ "$EXISTS" == true ]] || return 1; printf '%s' "$RELEASE_JSON" ;;
    'release list') printf '[]' ;;
    'release create') printf 'created %s\n' "$3"; return "$CREATE_STATUS" ;;
    'release upload') printf 'uploaded %s\n' "$4" ;;
    *) return 99 ;;
  esac
}
source "$REPO/scripts/release-gdo.sh"
''', cwd=root, FILES_JSON=json.dumps([SECPLUS]), ESPHOME_VERSION="2026.10.1",
                ESPHOME_DEV="false", EXISTS=exists, RELEASE_JSON=json.dumps({"assets": assets or []}), CREATE_STATUS=create_status)
            self.assertEqual(snapshot.read_bytes(), before)
            linked_release = json.loads(manifest.read_text()).get("release_url")
            if result.returncode == 0 and expected_link:
                self.assertEqual(linked_release,
                    "https://github.com/CircuitSetup/circuitsetup-esphome/releases/tag/"
                    "circuitsetup-secplus-garage-door-opener-v1.6.0-esphome-v2026.10.1-gdolib-v1.4.0")
            else:
                self.assertIsNone(linked_release)
            return result

    def test_release_creation_uses_captured_version(self):
        result = self.release()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("created circuitsetup-secplus-garage-door-opener-v1.6.0-esphome-v2026.10.1-gdolib-v1.4.0", result.stdout)

    def test_partial_release_can_receive_its_missing_binary(self):
        result = self.release(exists="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("uploaded firmware/circuitsetup-gdo-default-2026.10.1.bin", result.stdout)

    def test_complete_release_is_not_republished(self):
        import hashlib
        result = self.release(exists="true", assets=[{
            "name": "circuitsetup-gdo-default-2026.10.1.bin",
            "digest": "sha256:" + hashlib.sha256(b"firmware").hexdigest(),
        }])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("uploaded", result.stdout)
        self.assertNotIn("created", result.stdout)

    def test_different_or_unverifiable_release_binary_is_not_linked(self):
        for digest in ("sha256:" + "0" * 64, None):
            with self.subTest(digest=digest):
                result = self.release(exists="true", expected_link=False, assets=[{
                    "name": "circuitsetup-gdo-default-2026.10.1.bin", "digest": digest,
                }])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("uploaded", result.stdout)
                self.assertNotIn("created", result.stdout)

    def test_publication_failure_is_not_swallowed(self):
        result = self.release(create_status="1")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
