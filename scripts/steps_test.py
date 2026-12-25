#!/usr/bin/env python3
"""Tests of what the steps say when something is missing or wrong: python3 scripts/steps_test.py

Each runs in a terminal of its own, as a customer runs it, with stand-ins for sudo, apt-get, docker,
kubectl, curl and the like, and with a temporary folder in place of /etc. No container is needed;
scripts/run_platform.py runs every step for real.
"""
import json
import os
import pathlib
import pty
import re
import shutil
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
    case "$1" in
      history) cat "$FAKES/history.json" 2>/dev/null || { echo "Error: release: not found" >&2; exit 1; } ;;
      get) case "$*" in *"--revision 1 "*) cat "$FAKES/values.yaml" ;; *) cat "$FAKES/values-failed.yaml" ;; esac ;;
      upgrade) case "$*" in *"-f -"*) cat > "$FAKES/values-used.yaml" ;; esac ;;
    esac ;;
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
            (here / "bin" / name).symlink_to(subprocess.run(["which", os.environ.get("AWK", "awk") if name == "awk" else name], capture_output=True, text=True).stdout.strip())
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

    def sends(self, name, *lines):
        """A block that a customer added, with these lines where the username and password are."""
        return (f'prometheus.remote_write "{name}" {{\n  endpoint {{\n    url = "https://else.example/push"\n\n    basic_auth {{\n'
                + "".join(f"      {line}\n" if line else "\n" for line in lines) + "    }\n  }\n}\n")

    def added(self, *blocks, before=True):
        """What the step makes of these blocks, beside Telopi's own; and what it says."""
        mine, machines = "\n".join(blocks), snippet("machines")
        text, _, files, _ = self.linux_again(mine + "\n" + machines if before else machines + "\n" + mine)
        return files[self.CONFIG], text

    OURS, NAME = 'password = sys.env("TELOPI_PASSWORD")', 'username = "c-test-old"'

    def test_only_what_uses_the_new_password_gets_the_username(self):
        for password in ('sys.env("TELOPI_PASSWORD_STAGE")', 'sys.env("MYSQL_TELOPI_PASSWORD")', '"TELOPI_PASSWORD"',
                         'sys.env("OTHER") // not sys.env("TELOPI_PASSWORD")'):
            with self.subTest(password):
                block = self.sends("other", self.NAME, "password = " + password)
                new, text = self.added(block)
                self.assertIn(block, new)
                self.assertNotIn("Look at", text)

    def test_a_username_that_is_no_plain_text_stays_and_is_named(self):
        for username in ('sys.env("X")', 'coalesce(sys.env("X"), "c-test-old")', 'local.file.user.content', '"c-" + "test-old"'):
            with self.subTest(username):
                block = self.sends("other", "username = " + username, self.OURS)
                new, text = self.added(block)
                self.assertIn(block, new)
                self.assertRegex(text, "(?m)^Look at other there: .* It must be c-test-a1b2c3[.]$")

    def test_the_username_changes_wherever_it_stands_in_its_block(self):
        for lines in ((self.OURS, self.NAME), (self.NAME, "", self.OURS), (self.NAME, "// a comment", self.OURS), (self.OURS, "// }", "", self.NAME),
                      (self.NAME + " // mine", "/* a { comment */", 'password=sys.env( "TELOPI_PASSWORD" ) // the key')):
            with self.subTest(lines):
                block = self.sends("other", *lines)
                new, text = self.added(block)
                self.assertIn(block.replace("c-test-old", "c-test-a1b2c3"), new)
                self.assertNotIn("Look at", text)
        two = self.sends("two", self.NAME, self.OURS) + "\n" + self.sends("three", self.NAME, 'password = sys.env("OTHER")')
        self.assertIn(self.sends("two", 'username = "c-test-a1b2c3"', self.OURS) + "\n" + self.sends("three", self.NAME, 'password = sys.env("OTHER")'), self.added(two)[0])

    def test_the_end_of_telopis_blocks_is_found(self):
        """However Telopi's own blocks were written, what stands below them stays."""
        machines, mine = snippet("machines"), snippet("mysql")
        exporter = re.search(r'(?ms)^prometheus.exporter.unix "machines" \{.*?^\}\n', machines)[0]
        for name, own in {"a comment after it": 'prometheus.exporter.unix "machines" {} // mine\n', "one line": 'prometheus.exporter.unix "machines" { }\n',
                          "indented": exporter.replace("\n}\n", "\n  }\n"), "after an attribute": exporter.replace("\n}\n", " }\n"),
                          "spaces": exporter.replace(' "machines" {', '   "machines"{'),
                          "braces in texts": 'prometheus.exporter.unix "machines" {\n  rootfs_path = "}{{" // {\n  /* {\n} */\n  procfs_path = `\n}{\n`\n}\n'}.items():
            for end in ("\n", "\r\n"):
                with self.subTest(name, end=end):
                    config = (own + "\n" + mine + "\n" + machines.replace(exporter, "")).replace("\n", end)
                    here = self.merge(config)
                    self.assertEqual(here[0], 0, here[2])
                    self.assertEqual(here[1], self.machines() + "\n" + mine.replace("c-test-old", "c-test-a1b2c3").replace("\n", end))

    def test_the_customers_comments_above_telopis_blocks_stay(self):
        """Only the lines that Telopi has published go, those of older versions too."""
        off = '// prometheus.scrape "mine" {\n//   targets = []\n//   }\n// }\n'
        for name in ("machines", "kubernetes"):
            ours, now = snippet(name), snippet(name, USERNAME="c-test-a1b2c3") + "\n"
            blocks = [m.start() for m in re.finditer(r'(?m)^(//.*\n)*[a-z_.]+ "[a-z_]+" \{$', ours)]
            for end in ("\n", "\r\n"):
                for at in blocks:  # above each block, and above its comment if it has one
                    header = ours.index('" {', at)
                    for place in {at, ours.rindex("\n", 0, header) + 1}:
                        old = (ours[:place] + off + ours[place:]).replace("\n", end)
                        status, new, _ = self.merge(old, name=name)
                        self.assertEqual((status, new), (0, now + off.replace("\n", end)), old[place - 80:place + 200])
                        self.assertEqual(self.merge(new, name=name)[1], new, "a second run changes nothing")
            both = snippet("mysql") + "\n" + off + ours + "\n" + snippet("redis")
            self.assertIn(both.replace(ours, "").replace("c-test-old", "c-test-a1b2c3").split("\n\n// Redis")[0], self.merge(both, name=name)[1])

    def test_the_comments_of_older_versions_go(self):
        """Every version of Telopi's own code that was published, when the history is here (the check on GitHub has it)."""
        for name in ("machines", "kubernetes"):
            path = f"integrations/{name}/alloy.alloy"
            git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout
            commits = git("log", "--format=%h", "origin/main", "--", path).split()
            self.assertTrue(commits or not os.environ.get("AWKS"), "no history of main")
            for commit in commits:
                with self.subTest(name, commit=commit):
                    old = git("show", f"{commit}:{path}")
                    self.assertEqual(self.merge(old, name=name)[:2], (0, snippet(name, USERNAME="c-test-a1b2c3")))

    def test_what_looks_like_telopis_block_inside_another_stays(self):
        for own in ('declare "mine" {\n  prometheus.scrape "machines" {\n    targets = []\n  }\n\n  // inside\n}\n',
                    'local.file "mine" {\n  filename = `\nprometheus.scrape "machines" {\n\n// a\n`\n}\n', '/*\nprometheus.scrape "machines" {\n\n// a\n*/\nlogging {\n  level = "warn"\n}\n'):
            with self.subTest(own):
                for before in (True, False):
                    self.assertIn(own, self.added(own, before=before)[0])

    def test_a_configuration_that_cannot_be_read_stays_as_it_is(self):
        machines, mine = snippet("machines"), snippet("mysql")
        bad = {"never closes": machines.replace("\n}\n", "\n", 1) + "\n" + mine, "closes too often": machines + "}\n" + mine, "a text without its end": machines + 'x "y" {\n  a = "b\n}\n' + mine,
               "a comment without its end": machines + "/* a\n" + mine, "a raw text without its end": machines + 'x "y" {\n  a = `b\n}\n' + mine,
               "two on a line": machines.rstrip("\n") + " logging {\n}\n" + mine}
        for name, config in bad.items():
            with self.subTest(name):
                text, calls, files, _ = self.linux_again(config)
                self.assertTrue(text.strip().splitlines()[-1].startswith("STOPPED: your configuration was not changed."), text)
                self.assertRegex(text, "(?m)^In .*config.alloy, (line [0-9]+: |the block .* does not end[.]$)")
                self.assertEqual(files, {self.CONFIG: config, self.SETTINGS: self.OLD_SETTINGS})
                self.assertNotIn("systemctl", calls)
        name = "never closes"
        text, files = self.docker_again({"config.alloy": bad[name]})
        self.assertIn("STOPPED", text.strip().splitlines()[-1])
        self.assertEqual(files, {"config.alloy": bad[name]})
        text, calls, files = self.kubernetes_again(snippet("kubernetes").replace("\n}\n", "\n", 1) + "\n" + mine)
        self.assertIn("STOPPED", text.strip().splitlines()[-1])
        self.assertEqual(files, {})
        self.assertNotIn("apply", calls)

    def merge(self, old, awk="awk", name="machines"):
        """(status, the merged configuration, the messages) of the steps' merge alone, byte for byte."""
        program = re.search(r"merged=\"\$\(awk [^\n]*?'\n(.*?)' pass=1", code("linux", TITLES["linux"]), re.S)[1]
        with tempfile.TemporaryDirectory() as d:
            for file, text in (("new", snippet(name, USERNAME="c-test-a1b2c3")), ("old", old + "\n")):
                (pathlib.Path(d) / file).write_bytes(text.encode())
            r = subprocess.run([awk, "-v", "user=c-test-a1b2c3", "-v", "address=https://ingest.example/c-test", "-v", "file=config.alloy", program,
                                "pass=1", f"{d}/new", "pass=2", f"{d}/old", "pass=3", f"{d}/old"], capture_output=True)
            return r.returncode, r.stdout.decode(), r.stderr.decode()

    def test_every_awk_merges_alike(self):
        """Debian and Ubuntu have mawk, Red Hat gawk, a Mac its own; the check on GitHub needs the first two (AWKS)."""
        need = os.environ.get("AWKS", "").split()
        awks = [a for a in ("awk", "mawk", "gawk", "original-awk") if shutil.which(a)]
        self.assertFalse(set(need) - set(awks), "not on this machine")
        everything = [snippet(d.name) for d in sorted((ROOT / "integrations").iterdir()) if (d / "alloy.alloy").is_file() and d.name not in ("machines", "kubernetes")]
        ü = '// Zürich „a"\n' + self.sends("ü", "/* ü */ " + self.OURS, "/* „ü" + '" */ ' + self.NAME)
        for name, rule in (("machines", ""), ("kubernetes", self.RULE)):
            ours = snippet(name).replace('\n}\n\nloki.source.kubernetes "kubernetes_logs"', "\n" + rule + '}\n\nloki.source.kubernetes "kubernetes_logs"')
            for old in ("", ours, ours + "\n" + "\n".join(everything) + ü, (ü + "\n".join(everything) + "\n" + ours).replace("\n", "\r\n"), ours + "}"):
                results = {a: self.merge(old, a, name) for a in awks}
                for a in awks:
                    self.assertEqual(results[a], results["awk"], a)
                if old.endswith("}"):
                    self.assertEqual(results["awk"][:2], (1, ""))
                    continue
                self.assertEqual(results["awk"][0], 0)
                self.assertNotIn("c-test-old", results["awk"][1])
                self.assertEqual("secret-things" in results["awk"][1], bool(rule and old))
                for block in (*everything, ü) if ü.strip() in old.replace("\r", "") else ():
                    self.assertIn(block.replace("c-test-old", "c-test-a1b2c3").strip(), results["awk"][1].replace("\r", ""))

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

    FAILED = 'Upgrade "alloy" failed: cannot patch {"revision":7,"status":"deployed","description":"Upgrade complete"} x'
    VALUES = "alloy:\n  envFrom:\n  - secretRef:\n      name: telopi-alloy\n  - secretRef:\n      name: mine\n"

    def install_alloy(self, *revisions, first=1, **more):
        """Kubernetes' step Install Alloy, when Helm knows these revisions: their status, or that and the description. Only 1 has good values."""
        usual = {"deployed": "Upgrade complete", "superseded": "Upgrade complete", "failed": self.FAILED, "pending-upgrade": "Preparing upgrade",
                 "uninstalled": "Uninstallation complete"}
        known = [(r, usual[r]) if isinstance(r, str) else r for r in revisions]
        history = json.dumps([{"revision": i, "updated": "2026-12-25T01:02:03Z", "status": s, "chart": "alloy-1.5.0", "app_version": "v1.12.0", "description": d}
                              for i, (s, d) in enumerate(known, first)], separators=(",", ":")) + "\n"
        files = {"history.json": history, "values.yaml": self.VALUES, "values-failed.yaml": "controller:\n  replicas: -1\n"} if revisions else {}
        text, calls, here = self.run_step("kubernetes", title="Install Alloy", files=files, **more)
        used = here / "values-used.yaml"
        return text, calls, used.read_text().strip() if used.exists() else None

    def test_kubernetes_helm_keeps_the_customers_values(self):
        text, _, used = self.install_alloy("deployed")
        self.assertEqual(used, self.VALUES.strip())
        self.assertEqual(text.strip(), "Done. Go on with the next step.")
        text, _, used = self.install_alloy()  # not installed yet
        self.assertEqual((text.strip(), used), ("Done. Go on with the next step.", ""))

    def test_kubernetes_helm_stops_when_it_cannot_read_the_values(self):
        for fail in ("helm:get", "helm:history"):
            with self.subTest(fail):
                text, calls, used = self.install_alloy("deployed", fail=fail)
                self.assertTrue(text.strip().splitlines()[-1].startswith("STOPPED: "), text)
                self.assertIn(f"E: {fail.replace(':', ' ')} failed", text)
                self.assertNotRegex(calls, "helm upgrade|kubectl")
                self.assertIsNone(used)

    def test_kubernetes_helm_uses_the_last_values_that_worked(self):
        for states in (("deployed", "failed"), ("deployed", "failed", "failed"), ("deployed", "pending-upgrade")):
            with self.subTest(states):
                text, _, used = self.install_alloy(*states)
                self.assertEqual(used, self.VALUES.strip())
                self.assertIn(f"version {len(states)}, did not finish. This step uses your settings from version 1,", text)
        bad, rolled = ("superseded", self.FAILED), ("failed", 'Rollback "alloy" failed: x')
        to = lambda n, status="superseded": (status, f"Rollback to {n}")
        for good, states in ((1, ("deployed", bad, rolled)),  # a failed upgrade, then a failed rollback
                             # After a rollback that failed on a version that worked, none is "deployed".
                             (1, ("superseded", rolled)), (2, ("failed", "superseded", rolled)), (2, ("superseded", "superseded", rolled)),
                             # Then a failed upgrade and another failed rollback: the last superseded one is no good one.
                             (2, ("superseded", "superseded", rolled, bad, rolled)), (1, ("superseded", ("superseded", "Preparing upgrade"), rolled)),
                             # A rollback that worked has the settings of the version it went back to.
                             (3, ("superseded", bad, to(1), rolled)), (4, ("superseded", bad, to(1), to(3), bad, rolled)), (3, ("superseded", bad, to(1, "deployed"), "failed"))):
            with self.subTest(states):
                text, calls, _ = self.install_alloy(*states)
                self.assertIn(f"helm get values alloy --namespace telopi --revision {good} -o yaml", calls)
                self.assertIn(f"version {len(states)}, did not finish. This step uses your settings from version {good},", text)
                self.assertEqual(text.strip().splitlines()[-1], "Done. Go on with the next step.")
        for states in (("failed", "uninstalled"), ("superseded", "uninstalled")):  # taken away on purpose, with its history kept
            text, _, used = self.install_alloy(*states)
            self.assertEqual((text.strip(), used), ("Done. Go on with the next step.", ""))
        text, _, used = self.install_alloy("failed")
        self.assertEqual(used, "")
        self.assertIn("starts with no settings of yours", text)

    def test_kubernetes_helm_stops_when_no_version_is_sure(self):
        rolled = ("failed", 'Rollback "alloy" failed: x')
        for first, states in ((1, ("superseded", ("superseded", "our own words"), rolled)), (1, ("failed", ("superseded", "Rollback to 1"), rolled)),
                              (4, (("superseded", "Rollback to 2"), rolled)), (5, ("failed", rolled))):
            with self.subTest(states):
                text, calls, used = self.install_alloy(*states, first=first)
                self.assertRegex(text.strip().splitlines()[-1], "^STOPPED: .*which version of Alloy worked last.* helm rollback alloy NUMBER")
                self.assertNotRegex(calls, "helm upgrade|kubectl")
                self.assertIsNone(used)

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
