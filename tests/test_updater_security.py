import hashlib
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

LINUX_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LINUX_DIR not in sys.path:
    sys.path.insert(0, LINUX_DIR)

import main_linux  # noqa: E402


class TestLinuxUpdaterAllowlist(unittest.TestCase):
    def test_accepts_trusted_https_urls(self):
        valid_urls = [
            "https://xiexievpn.com/cn/linux/version.json",
            "https://xiexievpn.com/cn/linux/xiexievpn_linux",
            "https://www.xiexievpn.com/en/linux/xiexievpn_linux",
            "https://XIEXIEVPN.COM/cn/linux/xiexievpn_linux",
            "https://xiexievpn.com:443/cn/linux/xiexievpn_linux",
            "https://github.com/xiexievpn/xiexievpn-linux/releases/download/v2.1.5/xiexievpn_linux",
            "https://github.com/XieXieVPN/xiexievpn-linux/releases/download/v2.1.5/xiexievpn_linux",
            "https://objects.githubusercontent.com/github-production-release-asset-2e65be/12345/abc?X-Amz-Signature=deadbeef",
            "https://release-assets.githubusercontent.com/github-production-release-asset/12345/xiexievpn_linux",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                self.assertTrue(main_linux.is_allowed_update_url(url))

    def test_rejects_untrusted_http_spoofed_and_malformed_urls(self):
        invalid_urls = [
            "",
            None,
            "http://xiexievpn.com/cn/linux/xiexievpn_linux",
            "http://github.com/xiexievpn/xiexievpn-linux/releases/download/v2.1.5/xiexievpn_linux",
            "file:///usr/bin/id",
            "ftp://xiexievpn.com/linux/xiexievpn_linux",
            "https://xiexievpn.com.evil.com/cn/linux/xiexievpn_linux",
            "https://evilxiexievpn.com/cn/linux/xiexievpn_linux",
            "https://evil.com/https://xiexievpn.com/xiexievpn_linux",
            "https://sub.xiexievpn.com/cn/linux/xiexievpn_linux",
            "https://xiexievpn.com@evil.com/xiexievpn_linux",
            "https://user:pass@xiexievpn.com/xiexievpn_linux",
            "https://xiexievpn.com\\@evil.com/xiexievpn_linux",
            "https://xiexievpn.com:8443/cn/linux/xiexievpn_linux",
            "https://xiexievpn.com./cn/linux/xiexievpn_linux",
            "https://xiexievpn.com/",
            "https://xiexievpn.com",
            "https://github.com/otherorg/xiexievpn-linux/releases/download/v1.0/xiexievpn_linux",
            "https://github.com/xiexievpn",
            "https://github.com/xiexievpn/",
            "https://github.com/xiexievpn/../evil/repo/releases/download/v1/xiexievpn_linux",
            "https://github.com/xiexievpn/%2e%2e/evil/repo/releases/download/v1/xiexievpn_linux",
            "https://raw.githubusercontent.com/xiexievpn/xiexievpn-linux/master/xiexievpn_linux",
            "https://objects.githubusercontent.com.evil.com/xiexievpn_linux",
            " https://xiexievpn.com/cn/linux/xiexievpn_linux",
            "https://xiexievpn.com/cn/linux/xiexievpn_linux\r\nEvil: header",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertFalse(main_linux.is_allowed_update_url(url))

    def test_redirect_validation_and_hop_enforcement(self):
        gh_url = "https://github.com/xiexievpn/xiexievpn-linux/releases/download/v2.1.5/xiexievpn_linux"
        self.assertEqual(
            main_linux.resolve_allowed_redirect(
                gh_url,
                "https://objects.githubusercontent.com/github-production-release-asset/123/xiexievpn_linux",
            ),
            "https://objects.githubusercontent.com/github-production-release-asset/123/xiexievpn_linux",
        )
        self.assertEqual(
            main_linux.resolve_allowed_redirect(
                "https://xiexievpn.com/cn/linux/latest",
                "/cn/linux/xiexievpn_linux",
            ),
            "https://xiexievpn.com/cn/linux/xiexievpn_linux",
        )
        self.assertIsNone(
            main_linux.resolve_allowed_redirect(gh_url, "http://objects.githubusercontent.com/xiexievpn_linux")
        )
        self.assertIsNone(
            main_linux.resolve_allowed_redirect(gh_url, "https://xiexievpn.com.evil.com/xiexievpn_linux")
        )
        self.assertIsNone(
            main_linux.resolve_allowed_redirect(gh_url, "https://github.com/attacker/repo/xiexievpn_linux")
        )

        # Multi-hop redirect to untrusted domain must be rejected.
        fake_session = mock.MagicMock()
        resp_evil = mock.MagicMock(status_code=302, headers={"Location": "https://evil.example/elf"})
        resp_evil.__enter__.return_value = resp_evil
        fake_session.get.return_value = resp_evil
        self.assertIsNone(
            main_linux._resolve_download_url(fake_session, gh_url, {"http": None, "https": None})
        )

        # Multi-hop redirect to trusted GitHub asset CDN must pass.
        resp_redir = mock.MagicMock(
            status_code=302,
            headers={"Location": "https://release-assets.githubusercontent.com/asset/123/xiexievpn_linux"},
        )
        resp_redir.__enter__.return_value = resp_redir
        resp_ok = mock.MagicMock(status_code=206, headers={})
        resp_ok.__enter__.return_value = resp_ok
        fake_session.get.side_effect = [resp_redir, resp_ok]
        self.assertEqual(
            main_linux._resolve_download_url(fake_session, gh_url, {"http": None, "https": None}),
            "https://release-assets.githubusercontent.com/asset/123/xiexievpn_linux",
        )


class TestLinuxUpdaterSha256AndForceGate(unittest.TestCase):
    def setUp(self):
        main_linux.load_language()
        self.tmp = tempfile.TemporaryDirectory()
        self.sample_path = os.path.join(self.tmp.name, "xiexievpn_linux")
        self.sample_bytes = b"\x7fELF" + b"XiexieVPN-Linux-payload" * 4096
        with open(self.sample_path, "wb") as f:
            f.write(self.sample_bytes)
        self.expected_sha = hashlib.sha256(self.sample_bytes).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def test_sha256_accepts_matching_lowercase_and_uppercase(self):
        ok, reason, actual = main_linux.verify_file_sha256(self.sample_path, self.expected_sha)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")
        self.assertEqual(actual, self.expected_sha)

        ok_upper, reason_upper, _ = main_linux.verify_file_sha256(self.sample_path, self.expected_sha.upper())
        self.assertTrue(ok_upper)
        self.assertEqual(reason_upper, "ok")

    def test_sha256_fails_closed_on_mismatch_missing_or_malformed(self):
        ok, reason, actual = main_linux.verify_file_sha256(self.sample_path, "0" * 64)
        self.assertFalse(ok)
        self.assertEqual(reason, "sha256_mismatch")
        self.assertEqual(actual, self.expected_sha)

        for bad_hash in (None, "", "   ", "deadbeef", "g" * 64, self.expected_sha + "0"):
            with self.subTest(bad_hash=bad_hash):
                ok_bad, reason_bad, _ = main_linux.verify_file_sha256(self.sample_path, bad_hash)
                self.assertFalse(ok_bad)
                self.assertEqual(reason_bad, "missing_or_invalid_sha256")

        ok_missing, reason_missing, _ = main_linux.verify_file_sha256(
            os.path.join(self.tmp.name, "missing_bin"), self.expected_sha
        )
        self.assertFalse(ok_missing)
        self.assertEqual(reason_missing, "file_missing")

    def test_download_file_rejects_disallowed_url_and_bad_sha_without_network(self):
        out_path = os.path.join(self.tmp.name, "blocked_bin")
        with mock.patch.object(main_linux.requests, "Session") as mock_sess:
            self.assertFalse(
                main_linux.download_file(
                    "https://xiexievpn.com.evil.com/xiexievpn_linux",
                    out_path,
                    expected_sha256=self.expected_sha,
                )
            )
            self.assertFalse(
                main_linux.download_file(
                    "https://xiexievpn.com/cn/linux/xiexievpn_linux",
                    out_path,
                    expected_sha256="invalid-sha",
                )
            )
            mock_sess.assert_not_called()

    def test_download_file_deletes_artifact_on_sha256_mismatch(self):
        out_path = os.path.join(self.tmp.name, "downloaded_elf")
        fake_sess = mock.MagicMock()

        probe_resp = mock.MagicMock(status_code=200, headers={})
        probe_resp.__enter__.return_value = probe_resp

        stream_resp = mock.MagicMock(
            status_code=200,
            headers={"Content-Length": str(len(self.sample_bytes))},
        )
        stream_resp.__enter__.return_value = stream_resp
        stream_resp.raise_for_status.return_value = None
        stream_resp.iter_content.return_value = [self.sample_bytes]

        fake_sess.get.side_effect = [probe_resp, probe_resp, stream_resp, stream_resp]

        with mock.patch.object(main_linux.requests, "Session", return_value=fake_sess), \
             mock.patch.object(main_linux.time, "sleep"):
            ok = main_linux.download_file(
                "https://xiexievpn.com/cn/linux/xiexievpn_linux",
                out_path,
                expected_sha256="0" * 64,
            )
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(out_path))

    def test_show_update_dialog_fails_closed_without_sha256_or_untrusted_url(self):
        with mock.patch.object(main_linux, "is_updating", False), \
             mock.patch.object(main_linux, "messagebox") as mock_mb, \
             mock.patch.object(main_linux, "perform_update") as mock_dl, \
             mock.patch.object(main_linux, "_exit_for_mandatory_update") as mock_exit:
            main_linux.show_update_dialog({
                "version": "9.9.9",
                "downloadUrl": "https://xiexievpn.com/cn/linux/xiexievpn_linux",
                "updateType": "force",
            })
            mock_dl.assert_not_called()
            mock_mb.showerror.assert_called_once()
            mock_exit.assert_called_once()

            mock_mb.reset_mock()
            mock_exit.reset_mock()
            main_linux.show_update_dialog({
                "version": "9.9.9",
                "downloadUrl": "https://xiexievpn.com.evil.com/xiexievpn_linux",
                "sha256": self.expected_sha,
                "updateType": "force",
            })
            mock_dl.assert_not_called()
            mock_mb.showerror.assert_called_once()
            mock_exit.assert_called_once()

    def test_force_update_gate_exits_on_decline_and_downloads_on_accept(self):
        manifest = {
            "version": "9.9.9",
            "downloadUrl": "https://xiexievpn.com/cn/linux/xiexievpn_linux",
            "sha256": self.expected_sha,
            "updateType": "force",
            "releaseNotes": "Mandatory Linux security update",
        }
        with mock.patch.object(main_linux, "is_updating", False), \
             mock.patch.object(main_linux, "messagebox") as mock_mb, \
             mock.patch.object(main_linux, "perform_update") as mock_dl, \
             mock.patch.object(main_linux, "_exit_for_mandatory_update") as mock_exit:
            # Declining a force update cleanly exits the outdated client.
            mock_mb.askyesno.return_value = False
            main_linux.show_update_dialog(manifest)
            mock_mb.askyesno.assert_called_once()
            mock_dl.assert_not_called()
            mock_exit.assert_called_once()

            # Accepting a force update calls perform_update with sha256 and is_force=True.
            mock_mb.reset_mock()
            mock_exit.reset_mock()
            mock_mb.askyesno.return_value = True
            main_linux.show_update_dialog(manifest)
            mock_dl.assert_called_once_with(manifest["downloadUrl"], self.expected_sha, is_force=True)
            mock_exit.assert_not_called()

            # Declining an optional update does NOT exit.
            mock_mb.reset_mock()
            mock_dl.reset_mock()
            mock_exit.reset_mock()
            mock_mb.askyesno.return_value = False
            main_linux.show_update_dialog(dict(manifest, updateType="optional"))
            mock_dl.assert_not_called()
            mock_exit.assert_not_called()

    def test_perform_update_fails_closed_on_force_update(self):
        with mock.patch.object(main_linux, "is_updating", False), \
             mock.patch.object(main_linux, "messagebox") as mock_mb, \
             mock.patch.object(main_linux, "_exit_for_mandatory_update") as mock_exit:
            main_linux.perform_update("http://xiexievpn.com/cn/linux/xiexievpn_linux", self.expected_sha, is_force=True)
            mock_mb.showerror.assert_called_once()
            mock_exit.assert_called_once()

            mock_mb.reset_mock()
            mock_exit.reset_mock()
            main_linux.perform_update("https://xiexievpn.com/cn/linux/xiexievpn_linux", "", is_force=True)
            mock_mb.showerror.assert_called_once()
            mock_exit.assert_called_once()


class TestLinuxPrivilegeDropHygiene(unittest.TestCase):
    def test_validates_target_username_strictly(self):
        for good in ("zfz", "alice", "user_1", "dev-box"):
            with self.subTest(good=good):
                self.assertTrue(main_linux.is_valid_linux_username(good))

        for bad in ("", None, "root", "alice;id", "$(id)", "a b", "../etc", "Alice", "-flag"):
            with self.subTest(bad=bad):
                self.assertFalse(main_linux.is_valid_linux_username(bad))

    def test_build_demotion_command_quotes_all_arguments_safely(self):
        evil_display = ":0'; touch /tmp/pwned; '"
        evil_dir = "/tmp/my 'dir' $(id)"
        evil_argv = ["/opt/my app/xiexievpn_linux", "'; rm -rf /; '", "$(whoami)", "`uname`"]
        su_argv = main_linux.build_demotion_command(
            target_user="zfz",
            display=evil_display,
            script_dir=evil_dir,
            program_argv=evil_argv,
            home_dir="/home/zfz'test",
        )
        self.assertEqual(su_argv[:6], ["su", "-", "zfz", "-s", "/bin/sh", "-c"])
        inner_cmd = su_argv[6]
        self.assertIn(f"export DISPLAY={shlex.quote(evil_display)}", inner_cmd)
        self.assertIn(f"export HOME={shlex.quote('/home/zfz\'test')}", inner_cmd)
        self.assertIn(f"cd -- {shlex.quote(evil_dir)}", inner_cmd)
        for arg in evil_argv:
            self.assertIn(shlex.quote(arg), inner_cmd)

        # Verify POSIX /bin/sh syntax check passes on generated script.
        res = subprocess.run(["/bin/sh", "-n", "-c", inner_cmd], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        with self.assertRaises(ValueError):
            main_linux.build_demotion_command("root", ":0", "/tmp", ["python3"])
        with self.assertRaises(ValueError):
            main_linux.build_demotion_command("zfz;id", ":0", "/tmp", ["python3"])

    def test_auto_demotion_uses_scoped_xhost_only_never_global_local(self):
        xhost_calls = []
        exec_calls = []

        def fake_run(cmd, **kwargs):
            xhost_calls.append(cmd)
            return mock.MagicMock(returncode=0)

        def fake_execvp(prog, argv):
            exec_calls.append((prog, argv))
            raise SystemExit(0)

        with mock.patch.object(main_linux.os, "geteuid", return_value=0), \
             mock.patch.object(main_linux, "detect_desktop_user", return_value="zfz"), \
             mock.patch.object(main_linux.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(main_linux.os, "execvp", side_effect=fake_execvp), \
             mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False):
            with self.assertRaises(SystemExit):
                main_linux.auto_demotion()

        self.assertEqual(xhost_calls, [["xhost", "+SI:localuser:zfz"]])
        self.assertNotIn(["xhost", "+local:"], xhost_calls)
        self.assertEqual(len(exec_calls), 1)
        self.assertEqual(exec_calls[0][0], "su")
        self.assertEqual(exec_calls[0][1][:5], ["su", "-", "zfz", "-s", "/bin/sh"])


class TestLinuxVersionAndPackagingContract(unittest.TestCase):
    def test_tongbu_current_version_regex_and_build_contracts(self):
        with open(os.path.join(LINUX_DIR, "main_linux.py"), "r", encoding="utf-8") as f:
            main_src = f.read()
        # Exact regex used by tongbu-cli/linuxBuild.js (readLinuxVersion / bumpLinuxVersion)
        m = re.search(r'(CURRENT_VERSION\s*=\s*["\'])([^"\']+)(["\'])', main_src)
        self.assertIsNotNone(m)
        parts = m.group(2).split(".")
        self.assertGreaterEqual(len(parts), 3)
        self.assertTrue(all(p.isdigit() for p in parts))
        self.assertNotIn("+local:", main_src)

        with open(os.path.join(LINUX_DIR, "build_linux.sh"), "r", encoding="utf-8") as f:
            build_sh = f.read()
        self.assertNotIn("releases/latest/download", build_sh)
        self.assertIn("XRAY_SHA256=", build_sh)
        self.assertIn("HYSTERIA_SHA256=", build_sh)
        self.assertIn("sha256sum", build_sh)
        self.assertIn("--noupx", build_sh)

        wf_path = os.path.join(LINUX_DIR, ".github", "workflows", "build-linux.yml")
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_src = f.read()
        self.assertIn("name: xiexievpn-linux", wf_src)
        self.assertIn("SHA256SUMS.txt", wf_src)
        self.assertIn("actions/attest@v4", wf_src)
        self.assertIn("python3 -m unittest discover -s tests -v", wf_src)
        self.assertIn("bash build_linux.sh", wf_src)


if __name__ == "__main__":
    unittest.main()
