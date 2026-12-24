#!/usr/bin/env python3
"""Tests of the checks that say whether data arrived: python3 scripts/arrival_check_test.py

Each platform's last step, "Check that it arrived", and the Kafka guide's checks run as a customer
runs them, with stand-ins for kubectl, docker, curl, date, sleep and the like. The stand-ins share a
clock that only they move, so a check of two minutes takes no time, and they are as strict as the real
ones about addresses, time limits and --since. No cluster and no Alloy is needed;
scripts/run_platform.py and scripts/run_kafka.py run the same checks for real.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(os.environ.get("CATALOG", pathlib.Path(__file__).resolve().parent.parent))
NOTHING, PART = "NOTHING HAS REACHED TELOPI", "ONLY PART HAS REACHED TELOPI"
UNKNOWN, ARRIVED = "COULD NOT CHECK", "Telopi has received your data"
FAILS, LOGS_FAIL = "SENDING TO TELOPI FAILS just now", "SENDING LOGS TO TELOPI FAILS just now"
REFUSED = 'level=error msg="non-recoverable error" component_id=prometheus.remote_write.{} err="server returned HTTP status 401 Unauthorized"'
BLOCKED = 'level=warn msg="Failed to send batch, retrying" component_id=prometheus.remote_write.{} err="i/o timeout"'
LIMITED = 'level=warn msg="Failed to send batch, retrying" component_id=prometheus.remote_write.{} err="server returned HTTP status 429 Too Many Requests"'
# Where each guide's Alloy listens.
PORTS = {"kubernetes": 12345, "linux": 12345, "docker": 12399,
         "In Kubernetes": 12345, "On a Linux machine": 12346, "With Docker Compose": 12398}
# One stand-in for every command. The clock is in seconds; the check begins at 0, which is START for date.
FAKE = r'''
import datetime, json, os, pathlib, re, sys
START = 1_800_000_000
here = pathlib.Path(os.environ["FAKES"])
world, state = json.loads((here / "world").read_text()), json.loads((here / "state").read_text())
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]


def leave(code=0, text=""):
    (here / "state").write_text(json.dumps(state))
    sys.stdout.write(text)
    sys.exit(code)


def page(path, port, limit):
    """Alloy's answer, and curl's way to end: 7 nobody listens, 22 no such page, 28 too late."""
    if port != world["port"] or world["silent"]:
        leave(7)
    if path == "/-/ready":
        leave(0, "Alloy is ready.\n")
    if path == "/metrics":
        leave(0, world["before"] if state["clock"] < 100 and not state["asked"] and not state.update(asked=True) else world["after"])
    if path == "/api/v0/component/prometheus.exporter.kafka.kafka/metrics" and world["kafka"]:
        kafka = world["kafka"]
        state["log"] += [[state["clock"], line] for line in kafka["errors"]]
        state["clock"] += min(kafka["takes"], limit)
        leave(28 if kafka["takes"] > limit else 0, "" if kafka["takes"] > limit else "kafka_brokers 1\n")
    leave(22)


def since(text):
    """When a log is wanted from, in every form docker, kubectl and journalctl take."""
    if m := re.fullmatch(r"(\d+) ?(s|m|seconds?|minutes?)( ago)?", text):
        return state["clock"] - int(m[1]) * (60 if m[2][0] == "m" else 1)
    if m := re.fullmatch(r"@?(\d{9,})", text):
        return int(m[1]) - START
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() - START


def log(args):
    text = " ".join(args)
    m = re.search(r"--since(?:-time)?[= ](\d+ \w+ ago|\S+)", text)
    first = since(m[1]) if m else -10**9
    # A line can be read a second after it was written.
    leave(0, "".join(line + "\n" for at, line in state["log"] if at >= first and at + 1 <= state["clock"]))


if name == "sudo":
    if args == ["true"]:
        leave()
    state["clock"] += world["slow_sudo"]
    name, args = args[0], args[1:]
if name == "sleep":
    state["clock"] += int(args[0])
    leave()
if name == "date" or "date" in args:
    pod = "date" in args
    # The customer's computer and the cluster need not agree on the time.
    at = START + state["clock"] + (0 if pod or "-u" not in args else 300)
    form = args[-1][1:]
    leave(0, (str(at) if form == "%s" else datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime(form)) + "\n")
if name == "curl":
    url = re.fullmatch(r"http://127\.0\.0\.1:(\d+)(/.*)", args[-1])
    # This machine has a proxy, which does not know what 127.0.0.1 is here.
    if not url or "--noproxy * " not in " ".join(args):
        leave(7)
    page(url[2], int(url[1]), int(args[args.index("--max-time") + 1]) if "--max-time" in args else 10**6)
if "exec" in args:
    m = re.search(r"/dev/tcp/127\.0\.0\.1/(\d+); printf \"GET (\S+) ", args[-1])
    page(m[2], int(m[1]), int(args[args.index("timeout") + 1]) if "timeout" in args else 10**6)
if name == "journalctl" or "logs" in args:
    log(args)
if name == "systemctl":
    leave(0, "active\n")
leave()
'''


def numbers(which, total=0, retried=0, failed=0, pending=0, ended=True, nodes=0, logs=None, lost=0):
    """Alloy's own page of counts, as its version 1.23 writes them. ended: when the last batch did."""
    at = f'component_id="prometheus.remote_write.{which}",component_path="/",remote_name="a1",url="https://x/push"'
    out = ["HTTP/1.0 200 OK\r", "\r", "# TYPE prometheus_remote_storage_samples_total counter"]
    out += [f"prometheus_remote_storage_samples_{k}{{{at}}} {v}" for k, v in
            {"total": total, "retried_total": retried, "failed_total": failed, "pending": pending, "dropped_total": 7}.items()]
    out.append(f"prometheus_remote_storage_queue_highest_sent_timestamp_seconds{{{at}}} {ended if ended > 1 else '1.800000075e+09' if ended else 0}")
    if which == "kubernetes":
        out += [f'alloy_prometheus_relabel_metrics_written{{component_id="prometheus.relabel.{c}",component_path="/"}} {v}'
                for c, v in {"kubernetes_cadvisor": nodes, "kubernetes_kubelet": 0}.items()]
    if logs is not None:
        out.append(f'loki_write_sent_entries_total{{component_id="loki.write.kubernetes",host="x"}} {logs}')
        out.append(f'loki_write_dropped_entries_total{{component_id="loki.write.kubernetes",host="x",reason="ingester_error"}} {lost}')
    return "\n".join(out) + "\n"


EARLIER = 1_800_000_015  # when the last batch before the first reading ended


def both(which, counts, before):
    """The page 45 seconds into the check and the one at its end. Unless before says more, half had come by then."""
    if counts is None:
        return "", ""
    half = {k: float(v) // 2 for k, v in counts.items() if v is not None and k in ("total", "retried", "failed", "logs")}
    first = {**counts, **half, "ended": EARLIER if counts.get("ended", True) else False, **(before or {})}
    return numbers(which, **first), numbers(which, **counts)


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


def output(code, port, pages, log=(), kafka=None, slow_sudo=0):
    """What the check prints. log: (second, line); kafka: how reading it goes."""
    before, after = pages
    with tempfile.TemporaryDirectory() as d:
        folder = pathlib.Path(d)
        (folder / "world").write_text(json.dumps({"port": port, "before": before, "after": after, "silent": not after,
                                                  "kafka": kafka, "slow_sudo": slow_sudo}))
        (folder / "state").write_text(json.dumps({"clock": 0, "asked": False, "log": list(log)}))
        for name in ("kubectl", "docker", "curl", "sudo", "systemctl", "journalctl", "sleep", "date"):
            (folder / name).write_text(f"#!{sys.executable} -IS\n{FAKE}")
            (folder / name).chmod(0o755)
        env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "FAKES": d}
        return subprocess.run(["bash", "-c", code], env=env, capture_output=True, text=True, timeout=30).stdout


class LastStep(unittest.TestCase):
    PLATFORMS = {"kubernetes": "kubernetes", "linux": "machines", "docker": "machines"}

    def each(self, one, *more, log=None, nodes=0, logs=None, before=None, **counts):
        """On every platform the step says one of the verdicts, and more."""
        for platform, which in self.PLATFORMS.items():
            with self.subTest(platform):
                extra = {"nodes": nodes, "logs": logs} if which == "kubernetes" else {}
                self.says(self.step(platform, {**counts, **extra}, before, log), one, *more)

    def step(self, platform, counts, before=None, log=None):
        """What the platform's last step prints."""
        which = self.PLATFORMS[platform]
        return output(last_code(platform), PORTS[platform], both(which, counts, before), [(100, log.format(which))] if log else ())

    def says(self, text, one, *more):
        self.assertEqual([x for x in (NOTHING, UNKNOWN, PART, FAILS, LOGS_FAIL, ARRIVED) if x in text], [one], text)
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

    def test_sending_fails_after_data_arrived(self):
        """Told to wait, no batch ends any more; refused, each one ends and none is taken."""
        self.each(FAILS, "429", "Telopi has 860000", log=LIMITED, nodes=900, logs=5, total=900000, retried=40000, pending=2000, ended=EARLIER,
                  before={"total": 890000, "retried": 30000})
        self.each(FAILS, "401", "Telopi has 497000", log=REFUSED, nodes=900, logs=5, total=500000, failed=3000,
                  before={"total": 498000, "failed": 1000})

    def test_no_batch_ends_while_an_attempt_runs(self):
        """The running attempt counts as sent, so more seems taken than before."""
        self.each(FAILS, log=BLOCKED, nodes=900, logs=5, total=902000, retried=40000, pending=2000, ended=EARLIER,
                  before={"total": 890000, "retried": 30000})

    def test_a_refused_batch_while_the_next_attempt_runs(self):
        self.each(FAILS, log=REFUSED, nodes=900, logs=5, total=502000, failed=2000, pending=1000, before={"total": 500000, "failed": 1000})

    def test_an_error_that_alloy_repaired_itself(self):
        self.each(ARRIVED, ": 2000 metric values", "429", log=LIMITED, total=6000, retried=4000, nodes=900, logs=5,
                  before={"total": 1000, "retried": 0})

    def test_alloy_restarted_between_the_two_readings(self):
        self.each(ARRIVED, ": 1000 metric values", total=1000, nodes=900, logs=5, before={"total": 90000, "failed": 50, "logs": 700})

    def test_the_code_can_be_pasted(self):
        """zsh runs a pasted comment as a command, and an old bash takes ! for its history."""
        for platform in self.PLATFORMS:
            self.assertNotRegex(last_code(platform), r"(?m)^\s*#|!", platform)
        for name, code in kafka_checks().items():
            self.assertNotRegex(code, r"(?m)^\s*#|!", name)

    def test_this_machine_is_asked_past_a_proxy(self):
        """In every guide: with a proxy set, curl would ask the proxy for 127.0.0.1 and get no answer."""
        asked = [(file, call) for file, code in all_code() for line in code.replace("\\\n", " ").splitlines()
                 for call in re.findall(r"\b(?:curl|wget)\b[^|;]*(?:127\.0\.0\.1|localhost|\[::1\])", line)]
        self.assertGreaterEqual(len({file for file, _ in asked}), 2, "no longer finds the guides' code")
        for file, call in asked:
            self.assertRegex(call, r"^curl\b.* --noproxy '\*' ", file)

    def test_alloy_does_not_answer(self):
        for platform in self.PLATFORMS:
            with self.subTest(platform):
                self.says(self.step(platform, None), UNKNOWN)

    def test_one_reading_is_not_enough(self):
        """Without the first, a count from the start would again pass for sending now."""
        for platform, which in self.PLATFORMS.items():
            with self.subTest(platform):
                pages = "", numbers(which, total=5000, nodes=900, logs=9)
                self.says(output(last_code(platform), PORTS[platform], pages), UNKNOWN)

    def test_a_cluster_that_only_sends_that_its_targets_are_down(self):
        self.says(self.step("kubernetes", {"total": 20, "logs": 0}), NOTHING)

    def test_a_part_that_is_missing_is_named(self):
        for counts, part in (({"nodes": 0, "logs": 9}, "no container metrics"), ({"nodes": 900, "logs": 0}, "metrics, but no logs"),
                             ({"failed": 5000, "nodes": 900, "logs": 500}, "logs, but no metrics")):
            self.says(self.step("kubernetes", {"total": 5000, **counts}), PART, part)

    def test_only_logs_fail_now(self):
        """Pods that wrote nothing in between are no failure; lines given up while none arrive are."""
        counts = {"total": 5000, "nodes": 900, "logs": 500}
        self.says(self.step("kubernetes", {**counts, "lost": 40}, {"logs": 500, "lost": 0}), LOGS_FAIL, "500 log lines")
        self.says(self.step("kubernetes", {**counts, "lost": 40}, {"logs": 500, "lost": 40}), ARRIVED)
        self.says(self.step("kubernetes", {**counts, "lost": 40}, {"logs": 400, "lost": 0}), ARRIVED)


class KafkaGuide(unittest.TestCase):
    """The check of the second Alloy, which reads only Kafka."""
    NOTHING, UNREAD = "NOTHING ABOUT KAFKA", "KAFKA COULD NOT BE READ"
    ARRIVED = "Telopi has received your Kafka data"
    ERROR = 'level=error msg="cannot get consumer group" component_id=prometheus.exporter.kafka.kafka err=EOF'
    RUNS = {"takes": 1, "errors": []}

    def each(self, one, *more, counts, before=None, kafka=RUNS, log=(), slow_sudo=0):
        for part, code in kafka_checks().items():
            with self.subTest(part):
                text = output(code, PORTS[part], both("kafka", counts, before), log, kafka, slow_sudo)
                self.assertEqual([x for x in (self.NOTHING, UNKNOWN, self.UNREAD, FAILS, self.ARRIVED) if x in text], [one], text)
                for x in more:
                    self.assertIn(x, text)

    def test_it_arrives(self):
        self.each(self.ARRIVED, ": 300 metric", "Alloy's log shows no error.", counts={"total": 300})
        self.each(self.ARRIVED, ": 300 metric", counts={"total": 300, "pending": 300})

    def test_nothing_arrived(self):
        for log, counts in ((REFUSED, {"total": 300, "failed": 300}), (BLOCKED, {"total": 900, "retried": 600, "pending": 600, "ended": False}),
                            ("", {"ended": False})):
            self.each(self.NOTHING, counts=counts, log=[(80, log.format("kafka"))])

    def test_sending_fails_after_data_arrived(self):
        self.each(FAILS, "429", "Telopi has 860000", log=[(80, LIMITED.format("kafka"))], before={"total": 890000, "retried": 30000},
                  counts={"total": 900000, "retried": 40000, "pending": 2000, "ended": EARLIER})
        self.each(FAILS, "401", "Telopi has 497000", log=[(80, REFUSED.format("kafka"))], before={"total": 499000, "failed": 2000},
                  counts={"total": 500000, "failed": 3000})
        self.each(FAILS, log=[(80, BLOCKED.format("kafka"))], before={"total": 890000, "retried": 30000},
                  counts={"total": 902000, "retried": 40000, "pending": 2000, "ended": EARLIER})

    def test_an_error_that_alloy_repaired_itself(self):
        self.each(self.ARRIVED, ": 300 metric", log=[(80, LIMITED.format("kafka"))], counts={"total": 900, "retried": 600},
                  before={"total": 200, "retried": 0})

    def test_alloy_restarted_between_the_two_readings(self):
        self.each(self.ARRIVED, ": 300 metric", counts={"total": 300}, before={"total": 9000, "failed": 40})

    def test_kafka_stopped(self):
        """The exporter still gives the count of brokers it remembers, and logs why it could not read."""
        for takes in (0, 3):
            self.each(self.UNREAD, "err=EOF", counts={"total": 300}, kafka={"takes": takes, "errors": [self.ERROR]})

    def test_kafka_stopped_and_sudo_asks_again(self):
        self.each(self.UNREAD, counts={"total": 300}, kafka={"takes": 3, "errors": [self.ERROR]}, slow_sudo=60)

    def test_kafka_never_answers(self):
        self.each(self.UNREAD, counts={"total": 300}, kafka={"takes": 40, "errors": []})

    def test_kafka_is_back(self):
        """An error of an earlier reading no longer counts."""
        for second in (45, 80):
            self.each(self.ARRIVED, "err=EOF", counts={"total": 300}, log=[(second, self.ERROR)])

    def test_an_error_that_is_not_about_kafka(self):
        self.each(self.ARRIVED, counts={"total": 300, "failed": 0}, kafka={"takes": 1, "errors": [REFUSED.format("kafka")]})

    def test_another_alloy_answers(self):
        for part, code in kafka_checks().items():
            with self.subTest(part):
                pages = both("machines", {"total": 9}, None)
                self.assertIn(UNKNOWN, output(code, PORTS[part], pages, kafka=self.RUNS))

    def test_one_reading_is_not_enough(self):
        for part, code in kafka_checks().items():
            with self.subTest(part):
                self.assertIn(UNKNOWN, output(code, PORTS[part], ("", numbers("kafka", total=300)), kafka=self.RUNS))


if __name__ == "__main__":
    unittest.main()
