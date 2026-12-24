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
  helm)
    case "$1" in get) [ ! -e "$FAKES/values.yaml" ] || cat "$FAKES/values.yaml" ;; upgrade) case "$*" in *"-f -"*) cat > "$FAKES/values-used.yaml" ;; esac ;; esac ;;
  kubectl)
    case "$*" in *"-f -"*) cat > "$FAKES/applied" ;; *"--patch-file /dev/stdin"*) cat > "$FAKES/patch" ;; *"--from-env-file=/dev/stdin"*) cat > "$FAKES/secret" ;; esac
    case "$*" in *"get configmap telopi-alloy "*) cat "$FAKES/cluster.alloy" 2>/dev/null ;; *"get configmap telopi-alloy-kafka "*) cat "$FAKES/cluster-kafka.alloy" 2>/dev/null ;;
      *"get secret telopi-alloy "*) [ ! -e "$FAKES/has-secret" ] || echo secret/telopi-alloy ;; esac
    case "$*" in "auth can-i create $DENY"*) [ -z "$DENY" ] || { echo no; exit 1; } ;; "config current-context") echo my-cluster ;; esac ;;
esac
'''
COMMANDS = "sudo id curl apt-get gpg chown systemctl docker kubectl helm sleep"
TITLES = {"linux": "Install and start Alloy", "docker": "Put the password in .env", "kubernetes": "Put the password in a Secret"}


def snippet(name, environment="prod", **more):
    """An integration's code as a customer fills it in."""
    text = (ROOT / "integrations" / name / "alloy.alloy").read_text(encoding="utf-8")
    for key, value in {"USERNAME": "c-test-old", "INGEST_URL": "https://ingest.example/c-test", "ENVIRONMENT": environment, **more}.items():
        text = text.replace("${" + key + "}", value)
    return text


def code(platform, title, user="c-test-a1b2c3", alloy="// snippet"):
    doc = yaml.safe_load((ROOT / "platforms" / platform / "platform.yaml").read_text(encoding="utf-8"))
    text = next(s["code"] for s in doc["steps"] if s["title"] == title)
    for name, value in {"SNIPPET": alloy, "USERNAME": user, "INGEST_URL": "https://ingest.example/c-test", "ENVIRONMENT": "prod"}.items():
        text = text.replace("${" + name + "}", value)
    return text


class Steps(unittest.TestCase):
    def run_step(self, platform, password=KEY, answers="400", user="c-test-a1b2c3", fail="", without=(), folder=True, uid=0, title=None, deny="",
                 files=None, alloy="// snippet"):
        """(what the terminal shows, the commands that ran, the temporary folder). files: what the machine has already."""
        here = pathlib.Path(tempfile.mkdtemp(prefix="telopi-steps-test-"))
        self.addCleanup(subprocess.run, ["rm", "-rf", str(here)])
        for d in ("bin", "etc/alloy", "etc/default", "etc/apt/sources.list.d", "work"):
            (here / d).mkdir(parents=True)
        for name in COMMANDS.split():
            if name not in without:
                (here / "bin" / name).write_text(FAKE)
                (here / "bin" / name).chmod(0o755)
        for name in "bash sh cat touch chmod mkdir awk base64 cp date grep sed tail tr".split():  # the only real ones
            (here / "bin" / name).symlink_to(subprocess.run(["which", name], capture_output=True, text=True).stdout.strip())
        if folder:
            (here / "work/compose.yaml").write_text("")
        for name, text in (files or {}).items():
            (here / name).parent.mkdir(exist_ok=True)
            (here / name).write_text(text.replace("/etc/", f"{here}/etc/"))
        (here / "step.sh").write_text(code(platform, title or TITLES[platform], user, alloy).replace("/etc/", f"{here}/etc/"))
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

    CONFIG, SETTINGS = "etc/alloy/config.alloy", "etc/default/alloy"
    OLD_SETTINGS = """CONFIG_FILE="/etc/alloy/config.alloy"
CUSTOM_ARGS=""
RESTART_ON_UPGRADE=true
TELOPI_PASSWORD='the-old-one'
"""

    def linux_again(self, config, settings=OLD_SETTINGS, **more):
        """The Linux step on a machine that has these two files; the machine's files afterwards, by name."""
        files = {self.CONFIG: config, self.SETTINGS: settings, **more.pop("files", {})}
        text, calls, here = self.run_step("linux", files=files, alloy=(ROOT / "integrations/machines/alloy.alloy").read_text().rstrip("\n"), **more)
        now = {str(f.relative_to(here)): f for d in ("etc/alloy", "etc/default") for f in (here / d).iterdir()}
        return text, calls, {name: f.read_text().replace(f"{here}/etc/", "/etc/") for name, f in now.items()}, now

    def test_linux_again_keeps_what_the_customer_added(self):
        """MySQL, Redis and Nginx, added as their guides say, to the one file that the step has always written."""
        added = "\n".join((snippet("mysql"), snippet("redis", REDIS_ADDRESS="127.0.0.1:6379"), snippet("nginx", NGINX_LOG="x")))
        settings = self.OLD_SETTINGS + "MYSQL_DSN='telopi:it@(127.0.0.1:3306)/'\nREDIS_PASSWORD=\"a b$c\"\n"
        machines = snippet("machines", "old-name")
        for config in (machines + "\n" + added, added + "\n" + machines, machines + "\n\n\n" + added + "\n\n"):
            text, _, files, paths = self.linux_again(config, settings)
            self.assertRegex(text.strip().splitlines()[-1], r"^Done: ")
            self.assertRegex(text, "(?m)^What you added to .*config.alloy stays: mysql, redis, nginx[.]$")
            new = files[self.CONFIG]
            # Only the key's username changes in it: the password is the new key's.
            self.assertIn(added.replace("c-test-old", "c-test-a1b2c3").strip(), new)
            self.assertNotIn("c-test-old", new)
            self.assertNotIn("old-name", new)
            self.assertEqual(new.count('"machines" {'), 3)
            self.assertEqual(new.count("// Machines: "), 1)
            self.assertEqual(files[self.SETTINGS], settings.replace("TELOPI_PASSWORD='the-old-one'\n", "") + f"TELOPI_PASSWORD='{KEY}'\n")
            # What was there before is kept beside it, and only root reads the passwords.
            copies = sorted(n for n in files if ".before-" in n)
            self.assertEqual([files[n] for n in copies], [config, settings])
            self.assertFalse([n for n in copies if n.endswith(".alloy")], "Alloy would read a copy in a folder")
            self.assertEqual({paths[n].stat().st_mode & 0o777 for n in (self.SETTINGS, copies[1])}, {0o600})
            for name in copies:
                self.assertIn(name, text)
            # The same step once more changes nothing, so it leaves no copy.
            text, _, again, _ = self.linux_again(new, files[self.SETTINGS])
            self.assertEqual(again, {self.CONFIG: new, self.SETTINGS: files[self.SETTINGS]})

    def test_linux_a_first_time_and_nothing_added(self):
        text, _, here = self.run_step("linux")
        self.assertEqual((here / self.CONFIG).read_text(), "// snippet\n")
        self.assertEqual((here / self.SETTINGS).read_text().replace(f"{here}/etc/", "/etc/"), self.OLD_SETTINGS.replace("the-old-one", KEY))
        self.assertNotRegex(text, "What you added|before")
        text, _, files, _ = self.linux_again(snippet("machines"))
        self.assertNotIn("What you added", text)
        self.assertEqual(files[self.CONFIG], snippet("machines", USERNAME="c-test-a1b2c3"))
        self.assertEqual(files[self.SETTINGS], self.OLD_SETTINGS.replace("the-old-one", KEY))
        self.assertEqual(len(files), 4)

    def test_linux_the_packages_sample_goes_but_another_configuration_stays(self):
        sample = """// Sample config for Alloy.
//
// For a full configuration reference, see https://grafana.com/docs/alloy
logging {
  level = "warn"
}

prometheus.exporter.unix "default" {
  include_exporter_metrics = true
  disable_collectors       = ["mdadm"]
}

prometheus.scrape "default" {
  targets = array.concat(
    prometheus.exporter.unix.default.targets,
    [{
      // Self-collect metrics
      job         = "alloy",
      __address__ = "127.0.0.1:12345",
    }],
  )

  forward_to = [
  // TODO: components to forward metrics to (like prometheus.remote_write or
  // prometheus.relabel).
  ]
}
"""
        self.assertEqual(self.linux_again(sample)[2][self.CONFIG], snippet("machines", USERNAME="c-test-a1b2c3"))
        for own in (sample + "\n" + snippet("mysql"), 'prometheus.remote_write "ours" {\n  endpoint {\n    url = "https://else.example/push"\n    basic_auth {\n'
                    '      username = "me"\n      password = sys.env("OURS")\n    }\n  }\n}\n'):
            self.assertIn(own.replace("c-test-old", "c-test-a1b2c3").strip(), self.linux_again(own)[2][self.CONFIG])

    def test_linux_another_telopi_address(self):
        moved = snippet("mysql", INGEST_URL="https://ingest.example/c-before")
        new = self.linux_again(snippet("machines", INGEST_URL="https://ingest.example/c-before") + "\n" + moved)[2][self.CONFIG]
        self.assertNotIn("c-before", new)
        self.assertEqual(new.count('url = "https://ingest.example/c-test/mimir/api/v1/push"'), 2)

    def test_linux_keeps_other_settings(self):
        mine = 'CONFIG_FILE=/etc/alloy/\nCUSTOM_ARGS="--stability.level=experimental"\nRESTART_ON_UPGRADE=false\n'
        self.assertEqual(self.linux_again(snippet("machines"), mine)[2][self.SETTINGS], mine + f"TELOPI_PASSWORD='{KEY}'\n")

    def test_linux_an_alloy_that_reads_another_file_is_left_alone(self):
        text, calls, files, _ = self.linux_again("// mine\n", 'CONFIG_FILE="/etc/other.alloy"\n')
        self.assertRegex(text.strip().splitlines()[-1], "^STOPPED: .*other.alloy")
        self.assertEqual(files, {self.CONFIG: "// mine\n", self.SETTINGS: 'CONFIG_FILE="/etc/other.alloy"\n'})
        self.assertNotRegex(calls, "apt-get|systemctl")

    def test_linux_names_the_copies_when_alloy_does_not_start(self):
        text, _, files, _ = self.linux_again(snippet("machines") + "\n" + snippet("mysql"), fail="systemctl:is-active")
        last = text.strip().splitlines()[-1]
        self.assertTrue(last.startswith("NOT FINISHED"), last)
        for name in files:
            if ".before-" in name:
                self.assertIn(name, last)

    def test_linux_says_that_kafkas_own_alloy_needs_the_new_key(self):
        for user, says in (("c-test-old", True), ("c-test-a1b2c3", False)):
            kafka = snippet("kafka", USERNAME=user)
            text, _, files, _ = self.linux_again(snippet("machines"), files={"etc/alloy/kafka.alloy": kafka})
            self.assertEqual("systemctl restart telopi-kafka" in text, says)
            self.assertEqual(files["etc/alloy/kafka.alloy"], kafka)

    WRITE = {"docker": "Write Alloy's files", "kubernetes": "Write Alloy's configuration"}

    def machines(self, **more):
        return snippet("machines", USERNAME="c-test-a1b2c3", **more)

    def docker_again(self, files, **more):
        """Docker's first step in a folder telopi-alloy that has these files; its files afterwards, by name."""
        text, _, here = self.run_step("docker", title=self.WRITE["docker"], folder=False, alloy=self.new_part("machines"),
                                      files={f"work/telopi-alloy/{n}": t for n, t in files.items()}, **more)
        return text, {f.name: f.read_text().replace(f"{here}/etc/", "/etc/") for f in (here / "work/telopi-alloy").iterdir()}

    def new_part(self, name):
        return (ROOT / "integrations" / name / "alloy.alloy").read_text().rstrip("\n")

    def test_docker_again_keeps_what_the_customer_added(self):
        added = snippet("mysql") + "\n" + snippet("redis", REDIS_ADDRESS="127.0.0.1:6379")
        first = self.docker_again({})
        self.assertEqual(sorted(first[1]), ["compose.yaml", "config.alloy"])
        self.assertEqual(first[1]["config.alloy"], self.machines())
        self.assertNotRegex(first[0], "What you added|before")
        old = {"config.alloy": snippet("machines", "old-name") + "\n" + added, "compose.yaml": first[1]["compose.yaml"]}
        text, files = self.docker_again(old)
        self.assertEqual(files["config.alloy"], self.machines() + "\n" + added.replace("c-test-old", "c-test-a1b2c3"))
        self.assertIn("What you added to config.alloy stays: mysql, redis.", text)
        copies = [n for n in files if ".before-" in n]
        self.assertEqual([files[n] for n in copies], [old["config.alloy"]])
        self.assertIn(copies[0], text)
        self.assertEqual(text.strip().splitlines()[-1], "Done. Go on with the next step.")
        self.assertEqual(self.docker_again({n: files[n] for n in old})[1], {n: files[n] for n in old}, "a third run changes nothing")

    def test_docker_a_changed_compose_file_is_kept_beside_the_new_one(self):
        standard = self.docker_again({})[1]["compose.yaml"]
        text, files = self.docker_again({"compose.yaml": standard + "# mine\n"})
        self.assertEqual(files["compose.yaml"], standard)
        copy = next(n for n in files if n.startswith("compose.yaml.before-"))
        self.assertEqual(files[copy], standard + "# mine\n")
        self.assertRegex(text, f"{copy}(.|\n)*compose.override.yaml")
        text, files = self.docker_again({"compose.yaml": standard, "compose.override.yaml": "mine"})
        self.assertEqual(files["compose.override.yaml"], "mine")
        self.assertNotIn("compose.override.yaml", text)

    def test_docker_nothing_is_written_without_a_key(self):
        text, files = self.docker_again({"config.alloy": "// mine\n"}, user="YOUR_KEY_USERNAME")
        self.assertIn("STOPPED", text.strip().splitlines()[-1])
        self.assertEqual(files, {"config.alloy": "// mine\n"})

    def test_docker_keeps_other_settings_in_env(self):
        old = "MYSQL_DSN='telopi:it@(127.0.0.1:3306)/'\nTELOPI_PASSWORD='the-old-one'\nREDIS_PASSWORD=x"
        text, _, here = self.run_step("docker", files={"work/.env": old})
        self.assertEqual((here / "work/.env").read_text(), f"MYSQL_DSN='telopi:it@(127.0.0.1:3306)/'\nREDIS_PASSWORD=x\nTELOPI_PASSWORD='{KEY}'\n")
        copy, = (here / "work").glob(".env.before-*")
        self.assertEqual((copy.read_text(), copy.stat().st_mode & 0o777), (old, 0o600))
        self.assertIn(copy.name, text)

    RULE = """  rule {
    source_labels = ["__meta_kubernetes_namespace"]
    regex         = "secret-things"
    action        = "drop"
  }
"""

    def kubernetes_again(self, cluster, new=None, files=None, **more):
        """The step that writes the configuration, with this one in the cluster."""
        text, calls, here = self.run_step("kubernetes", title=self.WRITE["kubernetes"], alloy=new or self.new_part("kubernetes"),
                                          files={"cluster.alloy": cluster, **(files or {})}, **more)
        return text, calls, {f.name: f.read_text() for f in (here / "work").iterdir() if f.name != "compose.yaml"}

    def test_kubernetes_again_keeps_what_the_customer_added(self):
        """The cluster's configuration counts: the second run may be on another computer."""
        added = snippet("mysql") + '\nprometheus.scrape "kubernetes_pods" {\n  forward_to = [prometheus.remote_write.kubernetes.receiver]\n}\n'
        ours, old = snippet("kubernetes", USERNAME="c-test-a1b2c3"), snippet("kubernetes", "old-name")
        for cluster in (old + "\n" + added, added + "\n" + old):
            text, calls, files = self.kubernetes_again(cluster)
            self.assertEqual(files["config.alloy"], ours + "\n" + added.replace("c-test-old", "c-test-a1b2c3"))
            self.assertIn("What you added to the ConfigMap telopi-alloy stays: mysql, kubernetes_pods.", text)
            copy, = (n for n in files if ".before-" in n)
            self.assertEqual(files[copy], cluster)
            self.assertIn(copy, text)
            self.assertIn("create configmap telopi-alloy --from-file=config.alloy", calls)
            self.assertEqual(text.strip().splitlines()[-1], "Done. Go on with the next step.")
            self.assertEqual(self.kubernetes_again(files["config.alloy"])[2], {"config.alloy": files["config.alloy"]}, "a third run changes nothing")
        text, _, files = self.kubernetes_again("")
        self.assertEqual(files, {"config.alloy": ours})
        self.assertNotRegex(text, "What you added|before")

    def test_kubernetes_a_namespace_left_out_of_the_logs_stays_left_out(self):
        end = '\n}\n\nloki.source.kubernetes "kubernetes_logs"'
        def leave_out(text, rule):
            self.assertEqual(text.count(end), 1)
            return text.replace(end, "\n" + rule.rstrip("\n") + end)
        ours, mine = snippet("kubernetes", USERNAME="c-test-a1b2c3"), leave_out(snippet("kubernetes"), self.RULE)
        text, _, files = self.kubernetes_again(mine)
        self.assertEqual(files["config.alloy"], leave_out(ours, self.RULE))
        self.assertIn("The namespaces you left out of the logs stay left out.", text)
        # Another choice in the code they run now is the one that counts.
        other = self.RULE.replace("secret-things", "another")
        text, _, files = self.kubernetes_again(mine, leave_out(self.new_part("kubernetes") + "\n", other).rstrip("\n"))
        self.assertEqual(files["config.alloy"], leave_out(ours, other))
        self.assertNotIn("stay left out", text)

    def test_kubernetes_another_config_file_in_the_folder_is_kept_too(self):
        _, _, files = self.kubernetes_again(snippet("kubernetes"), files={"work/config.alloy": "// not in the cluster\n"})
        self.assertIn("// not in the cluster\n", [t for n, t in files.items() if n != "config.alloy"])
        self.assertIn(snippet("kubernetes"), [t for n, t in files.items() if n != "config.alloy"])

    def test_kubernetes_nothing_is_written_when_the_cluster_does_not_answer(self):
        text, calls, files = self.kubernetes_again("", files={"work/config.alloy": "// mine\n"}, fail="kubectl:--namespace")
        self.assertTrue(text.strip().splitlines()[-1].startswith("NOT FINISHED"), text)
        self.assertEqual(files, {"config.alloy": "// mine\n"})
        self.assertNotIn("apply", calls)

    def test_kubernetes_the_secrets_other_entries_stay(self):
        import base64
        _, calls, here = self.run_step("kubernetes", files={"has-secret": ""})
        self.assertEqual((here / "patch").read_text(), '{"data":{"TELOPI_PASSWORD":"%s"}}' % base64.b64encode(KEY.encode()).decode())
        self.assertNotIn("kubectl apply", calls)
        _, calls, here = self.run_step("kubernetes")
        self.assertEqual((here / "secret").read_text(), f"TELOPI_PASSWORD={KEY}\n")
        self.assertNotIn("patch", calls)
        self.assertIn("STOPPED: the Secret was not written", self.run_step("kubernetes", files={"has-secret": ""}, fail="kubectl:--namespace")[0])

    def test_kubernetes_helm_keeps_the_customers_values(self):
        mine = "alloy:\n  envFrom:\n  - secretRef:\n      name: telopi-alloy\n  - secretRef:\n      name: mine\n"
        self.assertEqual((self.run_step("kubernetes", title="Install Alloy", files={"values.yaml": mine})[2] / "values-used.yaml").read_text(), mine)
        text, _, here = self.run_step("kubernetes", title="Install Alloy", fail="helm:get")  # not installed yet
        self.assertEqual((here / "values-used.yaml").read_text(), "")
        self.assertEqual(text.strip(), "Done. Go on with the next step.")

    def test_kafkas_own_alloy_needs_the_new_key(self):
        for user, says in (("c-test-old", True), ("c-test-a1b2c3", False)):
            kafka = snippet("kafka", USERNAME=user)
            self.assertEqual("In kafka.alloy, change its username" in self.docker_again({"kafka.alloy": kafka})[0], says)
            self.assertEqual("telopi-alloy-kafka" in self.kubernetes_again("", files={"cluster-kafka.alloy": kafka})[0], says)

    def test_the_three_steps_merge_alike(self):
        """No step can include another's code, so the same part is in each."""
        part = {p: re.search(r"(?m)^ *merged=.*?^(.*?)^[^\n]*pass=1", code(p, t), re.S)[1]
                for p, t in {"linux": TITLES["linux"], **self.WRITE}.items()}
        self.assertEqual(part["linux"], part["docker"])
        self.assertEqual(part["linux"], part["kubernetes"])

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
            subprocess.run(["bash", "-c", code("docker", "Write Alloy's files")], cwd=d, check=True, capture_output=True)
            service = yaml.safe_load((pathlib.Path(d) / "telopi-alloy/compose.yaml").read_text())["services"]["alloy"]
            self.assertEqual((service["network_mode"], service["env_file"]), ("host", ".env"))
            self.assertEqual((pathlib.Path(d) / "telopi-alloy/config.alloy").read_text(), "// snippet\n")


if __name__ == "__main__":
    unittest.main()
