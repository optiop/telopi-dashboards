#!/usr/bin/env python3
"""Tests of what the steps say when something is missing or wrong: python3 scripts/steps_test.py

Each runs in a terminal of its own, as a customer runs it, with stand-ins for sudo, apt-get, docker,
kubectl, curl and the like, and with a temporary folder in place of /etc. No container is needed;
scripts/run_platform.py runs every step for real.
"""
import os
import pathlib
import pty
import re
import subprocess
import sys
import tempfile
import time
import unittest

import yaml

ROOT = pathlib.Path(os.environ.get("CATALOG", pathlib.Path(__file__).resolve().parent.parent))
KEY = "Abc123Abc123Abc123Abc123Abc123Ab"
# One stand-in for every command: it notes how it was called, and fails when the test says so.
FAKE = r'''#!/bin/bash
name="${0##*/}"; echo "$name $*" >> "$FAKES/calls"
case " $FAIL " in *" $name:$1 "*) echo "E: $name $1 failed" >&2; exit 100;; esac
case "$name" in
  sudo) exec "$@" ;;
  id) echo "${ID:-0}" ;;
  curl)
    case "$*" in *gpg.key*) echo key; exit;; esac
    cat > "$FAKES/asked"; n=$(($(cat "$FAKES/n" 2>/dev/null || echo 0) + 1)); echo $n > "$FAKES/n"
    set -- $ANSWERS; [ $n -le $# ] || n=$#
    printf %s "${!n}"; [ "${!n}" != 000 ] ;;
  gpg) cat > /dev/null ;;
  kubectl)
    case "$*" in *"-f -"*|*/dev/stdin*) cat > /dev/null ;; esac
    case "$*" in "auth can-i create $DENY"*) [ -z "$DENY" ] || { echo no; exit 1; } ;; "config current-context") echo my-cluster ;; esac ;;
esac
'''
COMMANDS = "sudo id curl apt-get gpg chown systemctl docker kubectl helm sleep"
TITLES = {"linux": "Install and start Alloy", "docker": "Put the password in .env", "kubernetes": "Put the password in a Secret"}


def code(platform, title, user="c-test-a1b2c3"):
    doc = yaml.safe_load((ROOT / "platforms" / platform / "platform.yaml").read_text(encoding="utf-8"))
    text = next(s["code"] for s in doc["steps"] if s["title"] == title)
    for name, value in {"SNIPPET": "// snippet", "USERNAME": user, "INGEST_URL": "https://ingest.example/c-test"}.items():
        text = text.replace("${" + name + "}", value)
    return text


class Steps(unittest.TestCase):
    def run_step(self, platform, password=KEY, answers="400", user="c-test-a1b2c3", fail="", without=(), folder=True, uid=0, title=None, deny=""):
        """(what the terminal shows, the commands that ran, the temporary folder)"""
        here = pathlib.Path(tempfile.mkdtemp(prefix="telopi-steps-test-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(here)])
        for d in ("bin", "etc/alloy", "etc/default", "etc/apt/sources.list.d", "work"):
            (here / d).mkdir(parents=True)
        for name in COMMANDS.split():
            if name not in without:
                (here / "bin" / name).write_text(FAKE)
                (here / "bin" / name).chmod(0o755)
        for name in "bash sh cat touch chmod mkdir".split():  # the only real ones
            (here / "bin" / name).symlink_to(subprocess.run(["which", name], capture_output=True, text=True).stdout.strip())
        if folder:
            (here / "work/compose.yaml").write_text("")
        (here / "step.sh").write_text(code(platform, title or TITLES[platform], user).replace("/etc/", f"{here}/etc/"))
        env = {"PATH": str(here / "bin"), "FAKES": str(here), "ANSWERS": answers, "FAIL": fail, "DENY": deny, "ID": str(uid)}
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(here / "work")
            os.execve(str(here / "bin/bash"), ["bash", str(here / "step.sh")], env)
        out, typed = b"", False
        while True:
            try:
                got = os.read(fd, 65536)
            except OSError:
                break
            if not got:
                break
            out += got
            if b"Ingest key password: " in out and not typed:
                time.sleep(0.1)
                os.write(fd, password.encode() + b"\n")
                typed = True
        os.waitpid(pid, 0)
        os.close(fd)
        calls = (here / "calls").read_text() if (here / "calls").exists() else ""
        text = out.decode().replace("\r\n", "\n")
        self.assertNotIn(KEY, text + calls, "the password shows")
        return text, calls, here

    def test_the_key_is_taken(self):
        for platform in TITLES:
            with self.subTest(platform):
                text, _, here = self.run_step(platform)
                self.assertRegex(text.strip().splitlines()[-1], r"Telopi takes your key\. Go on with the next step\.$")
                self.assertEqual((here / "asked").read_text(), f'user = "c-test-a1b2c3:{KEY}"\n')
                if platform != "kubernetes":
                    file = here / {"linux": "etc/default/alloy", "docker": "work/.env"}[platform]
                    self.assertIn(f"TELOPI_PASSWORD='{KEY}'\n", file.read_text())
                    self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_a_wrong_password_is_named_at_once(self):
        for platform in TITLES:
            with self.subTest(platform):
                text, calls, _ = self.run_step(platform, answers="401")
                self.assertIn("WRONG KEY", text.strip().splitlines()[-1])
                self.assertIn("c-test-a1b2c3", text)
                self.assertEqual(calls.count("sleep 10"), 6)

    def test_a_new_key_needs_a_moment(self):
        for platform in TITLES:
            with self.subTest(platform):
                text, _, _ = self.run_step(platform, answers="401 401 400")
                self.assertIn("Telopi takes your key", text)
                self.assertNotIn("WRONG KEY", text)

    def test_telopi_cannot_be_reached(self):
        for platform, says in {"linux": "CANNOT REACH TELOPI", "docker": "CANNOT REACH TELOPI", "kubernetes": "could not ask Telopi"}.items():
            with self.subTest(platform):
                text, _, _ = self.run_step(platform, answers="000")
                self.assertIn(says, text)
                self.assertNotIn("takes your key", text)

    def test_nothing_changes_without_a_password_or_a_key(self):
        for platform in TITLES:
            for more in ({"password": ""}, {"user": "YOUR_KEY_USERNAME"}, {"user": "<USERNAME>"}):
                with self.subTest(platform, **more):
                    text, calls, here = self.run_step(platform, **more)
                    self.assertIn("STOPPED", text.strip().splitlines()[-1])
                    self.assertNotRegex(calls, r"apt-get|systemctl|kubectl|curl")
                    self.assertFalse((here / "work/.env").exists())

    def test_linux_without_sudo(self):
        self.assertIn("Telopi takes your key", self.run_step("linux", without=["sudo"])[0])
        text, calls, _ = self.run_step("linux", without=["sudo"], uid=1000)
        self.assertIn("STOPPED: this needs root", text)
        self.assertNotIn("apt-get", calls)

    def test_linux_goes_on_when_another_repository_is_broken(self):
        self.assertIn("Telopi takes your key", self.run_step("linux", fail="apt-get:update")[0])

    def test_linux_says_that_it_did_not_finish(self):
        for fail in ("apt-get:install", "systemctl:restart", "systemctl:is-active"):
            with self.subTest(fail):
                text, _, _ = self.run_step("linux", fail=fail)
                self.assertIn("NOT FINISHED", text.strip().splitlines()[-1])
                self.assertNotIn("takes your key", text)

    def test_docker_names_what_is_missing(self):
        for more, says in (({"folder": False}, "not the folder telopi-alloy"), ({"fail": "docker:compose"}, "no docker compose"),
                           ({"fail": "docker:ps"}, "Docker does not answer you")):
            with self.subTest(says):
                text, _, here = self.run_step("docker", **more)
                self.assertIn(says, text)
                self.assertFalse((here / "work/.env").exists())

    def test_kubernetes_says_when_the_secret_was_not_written(self):
        text, _, _ = self.run_step("kubernetes", fail="kubectl:apply")
        self.assertIn("STOPPED: the Secret was not written", text)

    def test_kubernetes_checks_the_access_first(self):
        first = "Check your access and add the Helm charts"
        text, calls, _ = self.run_step("kubernetes", title=first)
        self.assertEqual(text.strip().splitlines()[-1], "Ready to install in the cluster my-cluster. Go on with the next step.")
        self.assertIn("helm repo update prometheus-community grafana\n", calls)
        for more, says in (({"without": ["kubectl"]}, "kubectl is not on this machine"), ({"without": ["helm"]}, "Helm is not on this machine"),
                           ({"fail": "kubectl:get"}, "kubectl does not reach your cluster"),
                           ({"deny": "clusterroles"}, "may not create these in the cluster: clusterroles."),
                           ({"fail": "helm:list"}, "kubectl reaches your cluster, but Helm does not")):
            with self.subTest(says):
                text, calls, _ = self.run_step("kubernetes", title=first, **more)
                last = text.strip().splitlines()[-1]
                self.assertTrue(last.startswith("STOPPED: "), last)
                self.assertIn(says, last)
                self.assertNotIn("helm repo", calls)
        self.assertIn("STOPPED", self.run_step("kubernetes", title=first, fail="helm:repo")[0])
        self.assertNotIn("apply", calls)

    def test_kubernetes_stops_a_step_at_its_first_error(self):
        for title, fail, never in (("Install kube-state-metrics", "kubectl:apply", "helm upgrade"), ("Install kube-state-metrics", "helm:upgrade", None),
                                   ("Write Alloy's configuration", "kubectl:apply", None), ("Install Alloy", "kubectl:apply", "helm upgrade"),
                                   ("Install Alloy", "helm:upgrade", "rollout restart"), ("Install Alloy", "kubectl:--namespace", None)):
            with self.subTest(title, fail=fail):
                self.assertTrue(self.run_step("kubernetes", title=title)[0].strip().endswith("Done. Go on with the next step."))
                text, calls, _ = self.run_step("kubernetes", title=title, fail=fail)
                self.assertTrue(text.strip().splitlines()[-1].startswith("NOT FINISHED"), text)
                self.assertNotIn("Done.", text)
                if never:
                    self.assertNotIn(never, calls)

    def check_step(self, log, metrics):
        """What the check of Kubernetes prints when Alloy logs and counts this."""
        with tempfile.TemporaryDirectory() as d:
            here = pathlib.Path(d)
            (here / "log").write_text(log)
            (here / "metrics").write_text(metrics)
            (here / "kubectl").write_text(f'#!/bin/sh\ncase "$*" in *" logs "*) cat {d}/log ;; *" exec "*) cat {d}/metrics ;; esac\n')
            (here / "sleep").write_text("#!/bin/sh\n")
            for name in ("kubectl", "sleep"):
                (here / name).chmod(0o755)
            r = subprocess.run([os.environ.get("STEP_SHELL", "bash"), "-c", code("kubernetes", "Check that it arrived")],
                               env={**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}, capture_output=True, text=True)
            self.assertEqual(r.stderr, "")
            return r.stdout.splitlines()

    def test_kubernetes_check_shows_only_the_last_errors(self):
        rw, loki = "prometheus.remote_write.kubernetes", "loki.write.kubernetes"
        line = 'ts={} level=error msg="failed" component_path=/ component_id={} error="server returned HTTP status 401 Unauthorized"\n'
        log = "".join(line.format(i, rw if i in (10, 70) else loki) for i in range(1, 101)) + "ts=101 level=info msg=fine\n"
        counts = f"""process_start_time_seconds 1
prometheus_remote_storage_samples_total{{component_id="{rw}"}} 50
prometheus_remote_storage_samples_failed_total{{component_id="{rw}"}} 50
prometheus_remote_storage_queue_highest_sent_timestamp_seconds{{component_id="{rw}"}} 9
loki_write_dropped_entries_total{{component_id="{loki}"}} 98
"""
        out = self.check_step(log, counts)
        self.assertEqual([x.split()[0] for x in out[1:6]], ["ts=10", "ts=70", "ts=98", "ts=99", "ts=100"])
        self.assertEqual(out[6], "(95 more lines like these are left out.)")
        self.assertTrue(out[7].startswith("NOTHING HAS REACHED TELOPI. An error above is the reason."), out)
        self.assertEqual(len(out), 8)
        few = self.check_step(line.format(1, loki), counts)
        self.assertEqual((len(few), few[1].split()[0]), (3, "ts=1"))
        self.assertEqual(self.check_step("ts=1 level=info msg=fine\n", counts)[1], "Alloy's log shows no error.")

    def test_docker_writes_its_compose_file(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["bash", "-c", code("docker", "Write Alloy's files")], cwd=d, check=True)
            service = yaml.safe_load((pathlib.Path(d) / "telopi-alloy/compose.yaml").read_text())["services"]["alloy"]
            self.assertEqual((service["network_mode"], service["env_file"]), ("host", ".env"))
            self.assertEqual((pathlib.Path(d) / "telopi-alloy/config.alloy").read_text(), "// snippet\n")


if __name__ == "__main__":
    unittest.main()
