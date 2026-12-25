#!/usr/bin/env python3
"""Runs a platform's steps for real, as a customer does, against a receiver that checks the key (README, "Platforms").

  run_platform.py linux-apt | linux-rpm | docker | kubernetes

linux-*: in a throwaway container with systemd; docker: on this machine's Docker, in a temporary
folder; kubernetes: on the current kubectl context, which must be a kind cluster whose nodes have the
two labels .github/workflows/platforms.yml gives them. Needs Docker and
PyYAML. Each step runs in bash with a terminal, where the password is typed when it asks.

These rounds, since customers mistype, change their minds and sit behind firewalls:
  1. a wrong password: the check step must show the 401;
  2. every step again with the right one: the check must show no error, and the data must arrive;
  3. every step again with another environment's name: the data must arrive under that name;
     then this receiver refuses everything: the check alone must say that sending fails now;
  4. every step again with an address nothing answers: the check must say that sending fails.
The password must never show in the terminal, and must be in no file or command it does not belong in.
"""
import base64
import http.server
import json
import os
import pathlib
import pty
import re
import secrets
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

from check_integrations import ROOT, collected_snippets

USER, PASSWORD, WRONG = "c-test-a1b2c3", secrets.token_hex(16), secrets.token_hex(16)
FIRST, SECOND = "first-env", "second-env"
PROMETHEUS = "telopi-steps-prometheus"
MACHINE = "telopi-steps-machine"
NODE = ["node_uname_info", "node_cpu_seconds_total", "node_load1", "node_memory_MemAvailable_bytes",
        "node_filesystem_avail_bytes", "node_network_receive_bytes_total"]
KUBE = ["kube_node_info", "kube_pod_info", "kube_deployment_status_replicas_available", "container_memory_working_set_bytes",
        "container_cpu_usage_seconds_total",
        # The server type and region, which platforms.yml gives kind's node.
        'kube_node_labels{label_node_kubernetes_io_instance_type="kind",label_topology_kubernetes_io_region="local"}']
# A machine with systemd, a user that may use sudo and nothing of Alloy's: what a fresh VM has.
ADD_USER = "RUN useradd -m customer && echo 'customer ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/customer\n"
IMAGES = {
    "linux-apt": "FROM ubuntu:24.04\nRUN apt-get update -q && apt-get install -yq systemd systemd-sysv dbus sudo && rm -rf /var/lib/apt/lists/*\n" + ADD_USER,
    "linux-rpm": "FROM amazonlinux:2023\nRUN dnf install -yq systemd dbus sudo shadow-utils && dnf clean all\n" + ADD_USER
                 # Ubuntu hosts' AppArmor stops sudo from reading a password file nobody may read (mode 0000).
                 + "RUN chmod 400 /etc/shadow\n",
}
# What a customer may add: another integration, with the key they had before.
ADDED = """
prometheus.exporter.self "added" { }

prometheus.scrape "added" {
  targets         = prometheus.exporter.self.added.targets
  scrape_interval = "15s"
  forward_to      = [prometheus.remote_write.added.receiver]
}

prometheus.remote_write "added" {
  external_labels = { cluster = sys.env("ADDED_NAME") }

  endpoint {
    url = "INGEST/mimir/api/v1/push"

    basic_auth {
      password = sys.env("TELOPI_PASSWORD") // the key's

      username = "c-test-before"
    }
  }
}
"""
# What the check step says at its end.
NOTHING, ARRIVED = "NOTHING HAS REACHED TELOPI", r"^Telopi has received your data: [1-9]"
FAILS = "SENDING TO TELOPI FAILS just now"
problems, received = [], []


def problem(text):
    print(f"PROBLEM: {text}", flush=True)
    problems.append(text)


def run(*cmd, check=True, **kw):
    return subprocess.run(cmd, check=check, text=True, capture_output=True, **kw)


class Receiver(http.server.BaseHTTPRequestHandler):
    """The ingest address: 401 for a wrong key; metrics go to Prometheus, logs are only counted."""
    protocol_version = "HTTP/1.1"
    refuse = None  # a status to give to everything, as when Telopi stops taking data

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if Receiver.refuse:
            code = Receiver.refuse
        elif self.headers.get("Authorization") != want:
            code = 401
        elif not body:  # a step asks whether the key is taken, with an empty request
            self.send_response(400)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        elif self.path == "/c-test/mimir/api/v1/push":
            keep = {k: v for k, v in self.headers.items() if k.lower().startswith(("content-", "x-prometheus"))
                    and k.lower() != "content-length"}
            try:
                code = urllib.request.urlopen(
                    urllib.request.Request("http://127.0.0.1:9099/api/v1/write", body, keep), timeout=10).status
            except urllib.error.HTTPError as e:
                code = e.code
        elif self.path == "/c-test/loki/loki/api/v1/push":
            code = 204
        else:
            code = 404
        received.append((self.path, code, len(body)))
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def terminal(cmd, password, seconds=600, **kw):
    """cmd in a terminal of its own, with password typed when it asks; its output."""
    pid, fd = pty.fork()
    if pid == 0:
        if kw.get("cwd"):
            os.chdir(kw["cwd"])
        os.execvp(cmd[0], cmd)
    out, typed, end = b"", False, time.time() + seconds
    while time.time() < end:
        if not select.select([fd], [], [], 1)[0]:
            continue
        try:
            got = os.read(fd, 65536)
        except OSError:  # the terminal closed
            break
        if not got:
            break
        out += got
        if not typed and b"Ingest key password: " in out:
            time.sleep(0.3)
            os.write(fd, password.encode() + b"\n")
            typed = True
    else:
        os.kill(pid, signal.SIGKILL)
        problem(f"a step did not end within {seconds} seconds")
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    text = out.decode(errors="replace").replace("\r\n", "\n")
    if password in text:
        problem("the password shows in the terminal")
        text = text.replace(password, "********")
    print("\n".join("    " + line[:300] for line in text.splitlines()[-25:]), flush=True)
    return code, text


def arrived(names, environment, seconds=180):
    """Waits until each metric has come in with the environment's name, sent in the last minute."""
    end = time.time() + seconds
    while True:
        missing = []
        for name in names:
            selector = f"{name[:-1]}," if name.endswith("}") else f"{name}{{"
            query = urllib.parse.quote(f'count(last_over_time({selector}cluster="{environment}"}}[1m]))')
            with urllib.request.urlopen(f"http://127.0.0.1:9099/api/v1/query?query={query}", timeout=10) as r:
                if not json.load(r)["data"]["result"]:
                    missing.append(name)
        if not missing or time.time() > end:
            return missing
        time.sleep(5)


class Platform:
    def __init__(self, target, ingest):
        self.target, self.id = target, target.split("-")[0]
        doc = yaml.safe_load((ROOT / "platforms" / self.id / "platform.yaml").read_text(encoding="utf-8"))
        snippets = collected_snippets(ROOT)
        # As the API joins and fills them (services/internal/app/platforms.go).
        self.snippet = "\n\n".join(snippets[c].rstrip("\n") for c in doc["collects"])
        self.steps, self.ingest = doc["steps"], ingest
        self.metrics = KUBE if self.id == "kubernetes" else NODE
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="telopi-steps-"))

    def fill(self, code, environment):
        code = code.replace("${SNIPPET}", self.snippet)
        for name, value in {"INGEST_URL": self.ingest, "USERNAME": USER, "ENVIRONMENT": environment}.items():
            code = code.replace("${" + name + "}", value)
        return code

    def round(self, environment, password, check=True, only_check=False, only=None):
        """Every step in order, in one terminal's folder; the output of the last, the check."""
        cwd, text, self.said = self.dir, "", ""
        for i, step in enumerate(self.steps, 1):
            last = i == len(self.steps)
            if last and not check:
                break
            if only_check and not last or only and step["title"] != only:
                continue
            print(f"  step {i}: {step['title']}", flush=True)
            code = self.fill(step["code"], environment)
            # The next step starts in the folder this one ended in, as in the customer's terminal.
            script = self.dir / "step.sh"
            where = f"\ncode=$?\npwd > '{self.dir}/pwd'\nexit $code\n" if self.id == "docker" else ""
            script.write_text(code + where, encoding="utf-8")
            if self.id == "linux":
                run("docker", "cp", str(script), f"{MACHINE}:/home/customer/step.sh")
                rc, text = terminal(["docker", "exec", "-it", "-u", "customer", MACHINE, "bash", "/home/customer/step.sh"], password)
            else:
                rc, text = terminal(["bash", str(script)], password, cwd=str(self.cwd(cwd)))
                cwd = self.cwd(cwd)
            self.said += text
            if rc != 0:
                problem(f"step {i} ({step['title']}) ended with {rc}")
            if stopped := re.search(r"^(STOPPED|NOT FINISHED).*", text, re.M):
                problem(f"step {i} ({step['title']}) says: {stopped[0]}")
        return text

    def add(self, code):
        """A customer adds code and a setting to what the steps wrote, with the key they had then."""
        if self.id == "linux":
            run("docker", "exec", "-i", MACHINE, "bash", "-c", "cat >> /etc/alloy/config.alloy; echo ADDED_NAME=added >> /etc/default/alloy", input=code)
        if self.id == "docker":
            for name, text in (("config.alloy", code), (".env", "ADDED_NAME=added\n")):
                with (self.cwd(self.dir) / name).open("a", encoding="utf-8") as f:
                    f.write(text)
        if self.id == "kubernetes":
            kubectl = ["kubectl", "--namespace", "telopi"]
            old = run(*kubectl, "get", "configmap", "telopi-alloy", "-o", r"jsonpath={.data.config\.alloy}").stdout
            new = run(*kubectl, "create", "configmap", "telopi-alloy", f"--from-literal=config.alloy={old}{code}", "--dry-run=client", "-o", "yaml").stdout
            run(*kubectl, "apply", "-f", "-", input=new)
            run(*kubectl, "patch", "secret", "telopi-alloy", "--type", "merge", "-p", '{"stringData":{"OTHER":"stays"}}')
            run(*kubectl, "create", "secret", "generic", "added", "--from-literal=ADDED_NAME=added")
            run("helm", "upgrade", "alloy", "grafana/alloy", "--namespace", "telopi", "--reuse-values",
                "--set", "alloy.envFrom[0].secretRef.name=telopi-alloy", "--set", "alloy.envFrom[1].secretRef.name=added")
            # Then a change that fails and a rollback that fails: the version before them stays "deployed".
            self.good = self.helm("--set", "service.type=ClusterIP")
            self.helm_fails()
            if self.helm_states()[self.good] != "deployed":
                problem(f"Helm no longer calls version {self.good} deployed: {self.helm_states()}")

    HELM = ["helm", "upgrade", "alloy", "grafana/alloy", "--namespace", "telopi", "--reuse-values"]

    def helm_states(self):
        """Each version of Alloy that Helm knows, and its status."""
        return {r["revision"]: r["status"] for r in json.loads(run("helm", "history", "alloy", "--namespace", "telopi", "-o", "json").stdout)}

    def helm(self, *change):
        """A change of the chart's settings that works; its version."""
        run(*self.HELM, *change)
        return max(self.helm_states())

    def helm_fails(self):
        """A change that the cluster refuses, and a rollback to it, which it refuses too."""
        for command in (lambda: [*self.HELM, "--set", "service.type=Nonsense"], lambda: ["helm", "rollback", "alloy", str(max(self.helm_states())), "--namespace", "telopi"]):
            before = max(self.helm_states())
            run(*command(), check=False)
            if (states := self.helm_states()).get(before + 1) != "failed":
                problem(f"the change of Alloy that should fail did not: {states}")

    def helm_rollbacks(self):
        """After a rollback that failed on a version that worked, Helm calls none deployed. The step must still find it."""
        for more in (False, True):
            run(*self.HELM, "--set", "service.type=Nonsense", check=False)
            bad = max(self.helm_states())
            self.good = self.helm("--set", "service.type=ClusterIP")
            run("helm", "rollback", "alloy", str(bad), "--namespace", "telopi", check=False)
            if more:  # now the last superseded version is one that failed
                self.helm_fails()
            states = self.helm_states()
            print(f"  Helm's versions: {states}", flush=True)
            if "deployed" in states.values() or states[self.good] != "superseded" or more and states[max(states) - 1] != "superseded":
                problem(f"Helm does not say what this test is about: {states}")
            self.round(SECOND, PASSWORD, only="Install Alloy")
            self.helm_kept()

    def helm_kept(self):
        """The step has installed Alloy with the settings of the last version that worked."""
        values = run("helm", "get", "values", "alloy", "--namespace", "telopi").stdout
        states = self.helm_states()
        if f"your settings from version {self.good}, the last that worked" not in self.said or states[max(states)] != "deployed":
            problem(f"the step did not use version {self.good}, the last that worked: {states}")
        if "name: added" not in values or "Nonsense" in values:
            problem("the customer's settings of the chart are not those that worked")

    def cwd(self, default):
        file = self.dir / "pwd"
        return pathlib.Path(file.read_text().strip()) if self.id == "docker" and file.is_file() else default

    def start(self):
        if self.id == "linux":
            run("docker", "build", "-t", MACHINE, "-", input=IMAGES[self.target])
            run("docker", "run", "-d", "--name", MACHINE, "--privileged", "--cgroupns=private",
                "--tmpfs", "/run", "--tmpfs", "/tmp", MACHINE, "/sbin/init")
            for _ in range(30):
                state = run("docker", "exec", MACHINE, "systemctl", "is-system-running", check=False).stdout.strip()
                if state in ("running", "degraded"):
                    return
                time.sleep(1)
            raise SystemExit(f"systemd did not start in the container: {state!r}")
        if self.id == "kubernetes":
            context = run("kubectl", "config", "current-context").stdout.strip()
            if not context.startswith("kind-"):
                raise SystemExit(f"Only on a throwaway kind cluster, not {context}")

    def leaks(self):
        """The password only where it belongs, and there only for its owner."""
        if self.id == "linux":
            inside = lambda script: run("docker", "exec", "-i", MACHINE, "bash", "-s", PASSWORD, input=script, check=False).stdout.split()
            found = inside('grep -rlF -- "$1" /etc /root /home /var/log /run/log /usr/local 2>/dev/null; true')
            if found != ["/etc/default/alloy"]:
                problem(f"the password is in {found}, not only in /etc/default/alloy")
            if (mode := inside("stat -c %a:%U /etc/default/alloy")) != ["600:root"]:
                problem(f"/etc/default/alloy is {mode}")
        if self.id == "docker":
            folder = self.cwd(self.dir)
            found = sorted(p.name for p in folder.rglob("*") if p.is_file() and PASSWORD in p.read_text(errors="replace"))
            if found != [".env"]:
                problem(f"the password is in {found}, not only in .env")
            if (mode := oct((folder / ".env").stat().st_mode & 0o777)) != "0o600":
                problem(f".env is {mode}")
        if self.id == "kubernetes":
            for kind in ("configmap", "deployment", "pod"):
                if PASSWORD in run("kubectl", "-n", "telopi", "get", kind, "-o", "yaml").stdout:
                    problem(f"the password is in a {kind}")

    def explain(self, name="alloy"):
        """After a failure: what the Alloy of that name logs, and whether the test cluster itself is broken."""
        folder = str(self.cwd(self.dir))
        commands = {
            "linux": [["docker", "exec", MACHINE, "systemctl", "status", name, "--no-pager", "-n", "0"],
                      ["docker", "exec", MACHINE, "journalctl", "-u", name, "--no-pager", "-n", "40"]],
            "docker": [["docker", "compose", "ps", "-a"], ["docker", "compose", "logs", "--no-color", "--tail", "40", name]],
            "kubernetes": [["kubectl", "--request-timeout=20s", *c] for c in (
                ["get", "pods", "-A", "-o", "wide"], ["get", "events", "-A", "--field-selector", "type=Warning"],
                ["-n", "kube-system", "logs", "-l", "k8s-app=kube-proxy", "--tail", "40", "--prefix"],
                ["-n", "kube-system", "logs", "-l", "k8s-app=kube-proxy", "--tail", "40", "--prefix", "--previous"],
                ["-n", "telopi", "logs", f"deployment/{name}", "-c", "alloy", "--tail", "40"])]}[self.id]
        for cmd in commands:
            print(f"== {' '.join(cmd)}", flush=True)
            r = run(*cmd, check=False, cwd=folder)
            text = (r.stdout + r.stderr).replace(PASSWORD, "********").replace(WRONG, "********")
            print("\n".join("    " + line[:300] for line in text.splitlines()[-60:]), flush=True)

    def stop(self):
        if self.id == "linux":
            run("docker", "rm", "-f", MACHINE, check=False)
        if self.id == "docker" and (self.cwd(self.dir) / "compose.yaml").is_file():
            run("docker", "compose", "down", "-v", cwd=self.cwd(self.dir), check=False)


def address():
    """This machine's address as a container reaches it, and this machine too: some steps ask Telopi from here."""
    if sys.platform == "darwin":  # Docker Desktop's host.docker.internal is a name only containers know.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # sends nothing: it only picks the network card
            return s.getsockname()[0]
    return run("hostname", "-I").stdout.split()[0]


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in (*IMAGES, "docker", "kubernetes"):
        raise SystemExit(__doc__)
    server = http.server.ThreadingHTTPServer(("", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run("docker", "rm", "-f", "-v", PROMETHEUS, check=False)
    run("docker", "run", "-d", "--name", PROMETHEUS, "-p", "127.0.0.1:9099:9090", "prom/prometheus:v3.5.0",
        "--config.file=/etc/prometheus/prometheus.yml", "--web.enable-remote-write-receiver")
    platform = Platform(sys.argv[1], f"http://{address()}:{server.server_port}/c-test")
    try:
        platform.start()

        # Debian and Ubuntu have mawk, which merges the configuration here; the images above must keep it so.
        if platform.target == "linux-apt" and "mawk" not in run("docker", "exec", MACHINE, "sh", "-c", 'readlink -f "$(command -v awk)"').stdout:
            problem("awk on this machine is not mawk")

        print("Round 1: a wrong password", flush=True)
        text = platform.round(FIRST, WRONG)
        if "WRONG KEY" not in platform.said or "Telopi takes your key" in platform.said:
            problem("the step that asks for the password does not say that it is wrong")
        if "HTTP status 401" not in text or NOTHING not in text:
            problem("the check step does not show the 401 of a wrong password, and that nothing arrived")

        print("Round 2: every step again, the right password", flush=True)
        text = platform.round(FIRST, PASSWORD)
        if "Telopi takes your key" not in platform.said or "WRONG KEY" in platform.said:
            problem("the step that asks for the password does not say that Telopi takes the key")
        if not re.search(r"^Alloy's log shows no error\.$", text, re.M) or not re.search(ARRIVED, text, re.M):
            problem("the check step shows an error, or does not say that the data arrived, with the right password")
        if missing := arrived(platform.metrics, FIRST):
            problem(f"did not arrive with the right password: {', '.join(missing)}")
        logs = [size for path, code, size in received if path.endswith("/loki/api/v1/push") and code == 204]
        if platform.id == "kubernetes" and not logs:
            problem("no logs arrived")
        platform.leaks()

        print("Round 3: every step again, another environment's name", flush=True)
        platform.add(ADDED.replace("INGEST", platform.ingest))
        platform.round(SECOND, PASSWORD, check=False)
        if missing := arrived(platform.metrics, SECOND):
            problem(f"did not arrive under the new environment's name: {', '.join(missing)}")
        if arrived(["alloy_build_info"], "added"):
            problem("what the customer added to Alloy does not arrive after the steps ran again")
        if platform.id == "kubernetes" and not run("kubectl", "-n", "telopi", "get", "secret", "telopi-alloy", "-o", "jsonpath={.data.OTHER}").stdout:
            problem("another entry of the Secret telopi-alloy is gone after the steps ran again")
        if platform.id == "kubernetes":
            platform.helm_kept()
        if "stays: added." not in platform.said or "config.alloy.before-" not in platform.said:
            problem("the steps do not say that what the customer added stays, and where the files from before are")

        print("Round 3a: the check alone, while Telopi refuses what it took before", flush=True)
        Receiver.refuse = 401
        text = platform.round(SECOND, PASSWORD, only_check=True)
        Receiver.refuse = None
        if "HTTP status 401" not in text or FAILS not in text or re.search(ARRIVED, text, re.M):
            problem("the check step does not say that sending fails now, after data arrived")

        if platform.id == "kubernetes":
            print("Round 3b: the check alone, while Alloy cannot reach the cluster it should read", flush=True)
            # An address kept for examples: nothing answers there. Alloy then finds nothing to send, and logs no error.
            blind = ["kubectl", "-n", "telopi", "set", "env", "deployment/alloy", "-c", "alloy"]
            run(*blind, "KUBERNETES_SERVICE_HOST=192.0.2.1")
            text = platform.round(SECOND, PASSWORD, only_check=True)
            if NOTHING not in text or re.search(ARRIVED, text, re.M):
                problem("the check step does not say that nothing arrived when Alloy has nothing to send")
            run(*blind, "KUBERNETES_SERVICE_HOST-")

        print("Round 4: every step again, an address nothing answers", flush=True)
        platform.ingest = f"http://{address()}:1/c-test"
        text = platform.round(SECOND, PASSWORD)
        if not re.search("Failed to send batch|error sending batch", text) or NOTHING not in text:
            problem("the check step does not show that Alloy cannot reach the address, and that nothing arrived")

        if platform.id == "kubernetes":
            print("Round 5: the step Install Alloy, after rollbacks that failed", flush=True)
            platform.helm_rollbacks()

        if wrong := sorted({(p, c) for p, c, _ in received if c not in (200, 204, 401)}):
            problem(f"the receiver answered {wrong}")
    finally:
        if problems or sys.exc_info()[0]:
            platform.explain()
        platform.stop()
        run("docker", "rm", "-f", "-v", PROMETHEUS, check=False)
    print(f"{sys.argv[1]}: {len(problems)} problems, {len(received)} requests received")
    for p in problems:
        print(f"  - {p}")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
