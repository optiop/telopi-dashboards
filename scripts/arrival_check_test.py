#!/usr/bin/env python3
"""Tests of each platform's last step, "Check that it arrived": python3 scripts/arrival_check_test.py

It runs the step as a customer does, with stand-ins for kubectl, docker, curl
and the like that give made-up logs and counts, so it needs no cluster and no
Alloy. scripts/run_platform.py runs the same steps for real.
"""

import os
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(os.environ.get("CATALOG", pathlib.Path(__file__).resolve().parent.parent))
NOTHING, PART = "NOTHING HAS REACHED TELOPI", "ONLY PART HAS REACHED TELOPI"
UNKNOWN, ARRIVED = "COULD NOT CHECK", "Telopi has received your data"
REFUSED = 'level=error msg="non-recoverable error" err="server returned HTTP status 401 Unauthorized"'
BLOCKED = 'level=warn msg="Failed to send batch, retrying" err="i/o timeout"'
# One stand-in for every command: it answers by what it was asked. For curl this machine has a proxy,
# which does not know what 127.0.0.1 is here.
FAKE = """#!/bin/sh
case "$(basename "$0") $*" in
  sleep*|"sudo true") ;;
  sudo*) exec "$@" ;;
  *" logs "*|journalctl*) cat "$FAKES/log" ;;
  curl*127.0.0.1*|curl*localhost*)
    case "$*" in *"--noproxy * "*) ;; *) exit 7 ;; esac
    case "$*" in *prometheus.exporter.kafka*) cat "$FAKES/kafka"; exit ;; esac
    [ -s "$FAKES/numbers" ] && cat "$FAKES/numbers" || exit 1 ;;
  *" exec "*prometheus.exporter.kafka*) [ -s "$FAKES/kafka" ] && cat "$FAKES/kafka" || exit 1 ;;
  *" exec "*) [ -s "$FAKES/numbers" ] && cat "$FAKES/numbers" || exit 1 ;;
  systemctl*) echo active ;;
esac
"""


def numbers(which, total=0, retried=0, failed=0, pending=0, ended=True, nodes=0, logs=None):
    """Alloy's own page of counts, as its version 1.23 writes them."""
    at = f'component_id="prometheus.remote_write.{which}",component_path="/",remote_name="a1",url="https://x/push"'
    out = ["HTTP/1.0 200 OK\r", "\r", "# TYPE prometheus_remote_storage_samples_total counter"]
    out += [f"prometheus_remote_storage_samples_{k}{{{at}}} {v}" for k, v in
            {"total": total, "retried_total": retried, "failed_total": failed, "pending": pending, "dropped_total": 7}.items()]
    out.append(f"prometheus_remote_storage_queue_highest_sent_timestamp_seconds{{{at}}} {'1.766532e+09' if ended else 0}")
    if which == "kubernetes":
        out += [f'alloy_prometheus_relabel_metrics_written{{component_id="prometheus.relabel.{c}",component_path="/"}} {v}'
                for c, v in {"kubernetes_cadvisor": nodes, "kubernetes_kubelet": 0}.items()]
    if logs is not None:
        out.append(f'loki_write_sent_entries_total{{component_id="loki.write.kubernetes",host="x"}} {logs}')
    return "\n".join(out) + "\n"


def last_code(platform):
    return yaml.safe_load((ROOT / "platforms" / platform / "platform.yaml").read_text(encoding="utf-8"))["steps"][-1]["code"]


def kafka_checks():
    """{part of the Kafka guide: its last code block, the check}"""
    text = (ROOT / "integrations" / "kafka" / "README.md").read_text(encoding="utf-8")
    parts = {name: text.split(f"### {name}\n", 1)[1].split("\n### ", 1)[0]
             for name in ("On a Linux machine", "With Docker Compose", "In Kubernetes")}
    return {name: re.findall(r"^```bash\n(.*?)^```$", part, re.M | re.S)[-1] for name, part in parts.items()}


def all_code():
    """(file, code) of everything a guide of the catalog gives to paste into a terminal."""
    for path in sorted((ROOT / "platforms").glob("*/platform.yaml")):
        for step in yaml.safe_load(path.read_text(encoding="utf-8")).get("steps") or []:
            yield str(path.relative_to(ROOT)), step.get("code") or ""
    for path in sorted((ROOT / "integrations").glob("*/README.md")):
        for code in re.findall(r"^```(?:bash|sh|shell)\n(.*?)^```$", path.read_text(encoding="utf-8"), re.M | re.S):
            yield str(path.relative_to(ROOT)), code


def last_step(platform, log, page):
    """What the platform's last step prints."""
    return output(last_code(platform), log, page)


def output(code, log, page, kafka=""):
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        (folder / "log").write_text(log + "\n" if log else "")
        (folder / "numbers").write_text(page)
        (folder / "kafka").write_text(kafka)
        for name in ("kubectl", "docker", "curl", "sudo", "systemctl", "journalctl", "sleep"):
            (folder / name).write_text(FAKE)
            (folder / name).chmod(0o755)
        env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "FAKES": d}
        return subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, timeout=30).stdout


class LastStep(unittest.TestCase):
    PLATFORMS = {"kubernetes": "kubernetes", "linux": "machines", "docker": "machines"}

    def each(self, one, *more, log="", nodes=0, logs=None, **counts):
        """On every platform the step says one of the three, and more."""
        for platform, which in self.PLATFORMS.items():
            with self.subTest(platform):
                extra = {"nodes": nodes, "logs": logs} if which == "kubernetes" else {}
                self.says(last_step(platform, log, numbers(which, **counts, **extra)), one, *more)

    def says(self, text, one, *more):
        self.assertEqual([x for x in (NOTHING, UNKNOWN, PART, ARRIVED) if x in text], [one], text)
        for x in more:
            self.assertIn(x, text)

    def test_data_arrives(self):
        self.each(ARRIVED, ": 5231 metric values", "Alloy's log shows no error.", total=5231, nodes=900, logs=120)

    def test_large_counts_as_alloy_writes_them(self):
        self.each(ARRIVED, ": 12345678 metric values", total="1.2345678e+07", nodes="2.5e+06", logs=3)

    def test_nothing_to_send_and_no_error(self):
        """What a customer once read as good news."""
        self.each(NOTHING, "Alloy's log shows no error.", ended=False)

    def test_a_wrong_password(self):
        self.each(NOTHING, "401", log=REFUSED, total=5231, failed=5231, nodes=900, logs=0)

    def test_a_wrong_password_whose_next_attempt_still_runs(self):
        self.each(NOTHING, "401", log=REFUSED, total=2000, failed=1000, pending=1000, nodes=900, logs=0)

    def test_the_next_batch_waits(self):
        """Read in the seconds before a batch leaves: what arrived still counts, and what waits does not."""
        self.each(ARRIVED, ": 1000 metric values", total=1000, pending=1000, nodes=900, logs=5)

    def test_a_few_values_refused(self):
        self.each(ARRIVED, ": 995 metric values", total=1000, failed=5, pending=1000, nodes=900, logs=5)

    def test_a_blocked_network_whose_attempt_still_runs(self):
        """Alloy counts an attempt as sent before it has an answer."""
        for pending in (2000, 9000):
            self.each(NOTHING, "Failed to send batch", log=BLOCKED, total=6000, retried=4000, pending=pending, ended=False, nodes=900, logs=0)

    def test_the_code_can_be_pasted(self):
        """zsh runs a pasted comment as a command, and an old bash takes ! for its history."""
        for platform in self.PLATFORMS:
            self.assertNotRegex(last_code(platform), r"(?m)^\s*#|!", platform)
        for name, code in kafka_checks().items():
            self.assertNotRegex(code, r"(?m)^\s*#|!", name)

    def test_this_machine_is_asked_past_a_proxy(self):
        """In every guide: with a proxy set, curl would ask the proxy for 127.0.0.1 and get no answer."""
        asked = [(file, line.strip()) for file, code in all_code() for line in code.replace("\\\n", " ").splitlines()
                 if re.search(r"\b(curl|wget)\b.*(127\.0\.0\.1|localhost|\[::1\])", line)]
        self.assertGreaterEqual(len({file for file, _ in asked}), 2, "no longer finds the guides' code")
        for file, line in asked:
            self.assertRegex(line, r"\bcurl\b.* --noproxy '\*' ", file)

    def test_a_blocked_network_that_opened_again(self):
        self.each(ARRIVED, ": 2000 metric values", total=6000, retried=4000, nodes=900, logs=5)

    def test_alloy_does_not_answer(self):
        for platform in self.PLATFORMS:
            with self.subTest(platform):
                self.says(last_step(platform, "", ""), UNKNOWN)

    def test_a_cluster_that_only_sends_that_its_targets_are_down(self):
        self.says(last_step("kubernetes", "", numbers("kubernetes", total=20, logs=0)), NOTHING)

    def test_a_part_that_is_missing_is_named(self):
        for counts, part in (({"nodes": 0, "logs": 9}, "no container metrics"), ({"nodes": 900, "logs": 0}, "metrics, but no logs"),
                             ({"failed": 5000, "nodes": 900, "logs": 500}, "logs, but no metrics")):
            self.says(last_step("kubernetes", "", numbers("kubernetes", total=5000, **counts)), PART, part)


class KafkaGuide(unittest.TestCase):
    """The check of the second Alloy, which reads only Kafka."""

    def test_its_last_line(self):
        nothing, unknown, unread = "NOTHING ABOUT KAFKA", "COULD NOT CHECK", "KAFKA COULD NOT BE READ"
        arrived = "Telopi has received your Kafka data: 300 metric"
        brokers, error = "kafka_brokers 1\n", 'level=error msg="cannot get consumer group" component_id=prometheus.exporter.kafka.kafka err=EOF'
        cases = {"arrived": ("", brokers, {"total": 300}, arrived),
                 "the next batch waits": ("", brokers, {"total": 300, "pending": 300}, arrived),
                 # The exporter still gives the count of brokers it remembers.
                 "Kafka stopped": (error, brokers, {"total": 300}, unread),
                 "Kafka never answers": ("", "", {"total": 300}, unread),
                 "wrong password": (REFUSED, brokers, {"total": 300, "failed": 300}, nothing),
                 "blocked": (BLOCKED, brokers, {"total": 900, "retried": 600, "pending": 600, "ended": False}, nothing),
                 "nothing to send": ("", brokers, {"ended": False}, nothing),
                 "another Alloy answers": ("", "", None, unknown)}
        for part, code in kafka_checks().items():
            for case, (log, kafka, counts, line) in cases.items():
                with self.subTest(f"{part}: {case}"):
                    page = numbers("machines", total=9) if counts is None else numbers("kafka", **counts)
                    text = output(code, log, page, kafka)
                    self.assertEqual([x for x in (nothing, unknown, unread, arrived) if x in text], [line], text)


if __name__ == "__main__":
    unittest.main()
