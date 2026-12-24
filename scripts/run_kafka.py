#!/usr/bin/env python3
"""Runs the Kafka guide for real, after a platform's own steps (README, "Checks").

  run_kafka.py linux-apt | linux-rpm | docker | kubernetes

Alloy does not start while it cannot reach Kafka. So the guide gives Kafka an Alloy of its own, and
this checks that the rest still arrives. It takes the commands from integrations/kafka/README.md:
  1. the platform's steps, then the guide's with an address nothing answers: the check must give the
     reason, and the platform's metrics must still arrive;
  2. Kafka's code in one Alloy with other code, as the guide forbids: Alloy must not start.
     If it does one day, the second Alloy is not needed any more;
  3. the guide's again with Kafka's address: the check must say all is well, and Kafka's metrics arrive;
     then Kafka stops: the check alone must say that Kafka cannot be read any more, and once Kafka is back,
     that all is well again; then this receiver refuses everything: it must say that sending fails now;
  4. Kafka's address, and one for Telopi that nothing answers: the check must say that nothing arrived.
Needs what run_platform.py needs, and starts a throwaway Kafka in Docker.
"""
import http.server
import pathlib
import re
import sys
import tempfile
import threading
import time

import run_platform as rp

KAFKA, IMAGE = "telopi-kafka-check", "apache/kafka-native:4.1.1"
ALLOY = "grafana/alloy:v1.23.0"
SECTIONS = {"linux": "On a Linux machine", "docker": "With Docker Compose", "kubernetes": "In Kubernetes"}


# What the check says at its end.
NOTHING, UNREAD = "NOTHING ABOUT KAFKA HAS REACHED TELOPI", "KAFKA COULD NOT BE READ"
ARRIVED = r"^Telopi has received your Kafka data: [1-9]"


def blocks(platform):
    """[(language, code)] of the guide's part for this platform, in order."""
    text = (rp.ROOT / "integrations" / "kafka" / "README.md").read_text(encoding="utf-8")
    part = text.split(f"### {SECTIONS[platform]}\n", 1)[1].split("\n### ", 1)[0]
    return re.findall(r"^```(\w+)\n(.*?)^```$", part, re.M | re.S)


def snippet(ingest, address):
    code = (rp.ROOT / "integrations" / "kafka" / "alloy.alloy").read_text(encoding="utf-8")
    for name, value in {"INGEST_URL": ingest, "USERNAME": rp.USER, "ENVIRONMENT": rp.FIRST, "KAFKA_ADDRESS": address,
                        "KAFKA_TOPICS": ".*", "KAFKA_GROUPS": ".*"}.items():
        code = code.replace("${" + name + "}", value)
    return code


def guide(platform, address, broken=False, only_check=False):
    """Every block of the guide for this address, as the customer runs them; the output of the last, the check."""
    folder, text = platform.cwd(platform.dir), ""
    code = snippet(platform.ingest, address)
    if broken:
        code = code.replace("kafka_uris", "kafka_urls")
    (folder / "kafka.alloy").write_text(code, encoding="utf-8")
    if platform.id == "linux":
        rp.run("docker", "cp", str(folder / "kafka.alloy"), f"{rp.MACHINE}:/etc/alloy/kafka.alloy")
        rp.run("docker", "exec", rp.MACHINE, "sh", "-c", "chown root:root /etc/alloy/kafka.alloy && chmod 600 /etc/alloy/kafka.alloy")
    for language, code in blocks(platform.id)[-1 if only_check else 0:]:
        if language == "yaml":
            (folder / "compose.override.yaml").write_text(code, encoding="utf-8")
            continue
        script = folder / "kafka.sh"
        script.write_text(code, encoding="utf-8")
        if platform.id == "linux":
            rp.run("docker", "cp", str(script), f"{rp.MACHINE}:/home/customer/kafka.sh")
            rc, text = rp.terminal(["docker", "exec", "-it", "-u", "customer", rp.MACHINE, "bash", "/home/customer/kafka.sh"], rp.PASSWORD)
        else:
            rc, text = rp.terminal(["bash", str(script)], rp.PASSWORD, cwd=str(folder))
        if rc != 0:
            rp.problem(f"a command of the guide ended with {rc}: {code.splitlines()[0]}")
    return text


def together(platform):
    """Whether one Alloy with the Machines code and Kafka's still runs after a minute, with an address nothing answers."""
    # The Machines snippet on every platform: the Kubernetes one ends by itself outside a cluster.
    machines = rp.collected_snippets(rp.ROOT)["machines"]
    for name, value in {"INGEST_URL": platform.ingest, "USERNAME": rp.USER, "ENVIRONMENT": rp.FIRST}.items():
        machines = machines.replace("${" + name + "}", value)
    with tempfile.TemporaryDirectory(prefix="telopi-steps-") as d:
        config = pathlib.Path(d) / "config.alloy"
        config.write_text(machines + "\n" + snippet(platform.ingest, f"{rp.address()}:1"), encoding="utf-8")
        rp.run("docker", "run", "-d", "--name", f"{KAFKA}-one", "-e", "TELOPI_PASSWORD=x", "-v", f"{config}:/etc/alloy/config.alloy:ro",
               ALLOY, "run", "--storage.path=/tmp/alloy", "/etc/alloy/config.alloy")
        for _ in range(60):
            if rp.run("docker", "inspect", "-f", "{{.State.Running}}", f"{KAFKA}-one").stdout.strip() == "false":
                log = rp.run("docker", "logs", f"{KAFKA}-one")
                if "Error Init Kafka Client" not in log.stdout + log.stderr:
                    rp.problem("one Alloy ended for another reason than Kafka")
                return False
            time.sleep(1)
        return True


def start_kafka(address):
    rp.run("docker", "run", "-d", "--name", KAFKA, "-p", "9092:9092",
           "-e", "KAFKA_NODE_ID=1", "-e", "KAFKA_PROCESS_ROLES=broker,controller",
           "-e", "KAFKA_LISTENERS=PLAINTEXT://:9092,CONTROLLER://:9093",
           "-e", f"KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://{address}:9092",
           "-e", "KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER",
           "-e", "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
           "-e", "KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093",
           "-e", "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1", IMAGE)
    for _ in range(60):
        if "Kafka Server started" in (r := rp.run("docker", "logs", KAFKA, check=False)).stdout + r.stderr:
            return
        time.sleep(1)
    raise SystemExit("Kafka did not start")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in (*rp.IMAGES, "docker", "kubernetes"):
        raise SystemExit(__doc__)
    server = http.server.ThreadingHTTPServer(("", 0), rp.Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    rp.run("docker", "rm", "-f", rp.PROMETHEUS, KAFKA, check=False)
    rp.run("docker", "run", "-d", "--name", rp.PROMETHEUS, "-p", "127.0.0.1:9099:9090", "prom/prometheus:v3.5.0",
           "--config.file=/etc/prometheus/prometheus.yml", "--web.enable-remote-write-receiver")
    platform = rp.Platform(sys.argv[1], f"http://{rp.address()}:{server.server_port}/c-test")
    try:
        platform.start()

        print("Round 1: the platform's steps, then Kafka at an address nothing answers", flush=True)
        platform.round(rp.FIRST, rp.PASSWORD, check=False)
        text = guide(platform, f"{rp.address()}:1")
        if "Alloy cannot read Kafka" not in text or "connection refused" not in text or "Telopi has received" in text:
            rp.problem("the check does not say that Kafka refuses the connection")
        if missing := rp.arrived(platform.metrics, rp.FIRST):
            rp.problem(f"did not arrive while Kafka cannot be reached: {', '.join(missing)}")

        print("Round 2: Kafka's code in the same Alloy, as the guide forbids", flush=True)
        if together(platform):
            rp.problem("one Alloy starts without Kafka now, so the guide need not give Kafka its own")

        print("A mistake in the code", flush=True)
        text = guide(platform, f"{rp.address()}:1", broken=True)
        if "Alloy cannot read Kafka" not in text or not re.search(r"Error: \S+\.alloy:\d+:\d+", text) or "no answer yet" in text:
            rp.problem("the check does not show a mistake in the code, with its line")

        print("Round 3: the guide again, with Kafka's address", flush=True)
        start_kafka(rp.address())
        text = guide(platform, f"{rp.address()}:9092")
        if "Alloy's log shows no error." not in text or not re.search(ARRIVED, text, re.M):
            rp.problem("the check does not say that Alloy reads Kafka, and that its data arrived")
        if missing := rp.arrived(["kafka_brokers", *platform.metrics], rp.FIRST):
            rp.problem(f"did not arrive with Kafka running: {', '.join(missing)}")

        print("Round 3b: the check alone, after Kafka stopped", flush=True)
        rp.run("docker", "stop", "-t", "5", KAFKA)
        text = guide(platform, f"{rp.address()}:9092", only_check=True)
        if UNREAD not in text or "level=error" not in text or re.search(ARRIVED, text, re.M):
            rp.problem("the check does not say that Kafka cannot be read any more")
        rp.run("docker", "rm", "-f", KAFKA)
        start_kafka(rp.address())

        print("Round 3c: the check alone, after Kafka is back", flush=True)
        text = guide(platform, f"{rp.address()}:9092", only_check=True)
        if UNREAD in text or not re.search(ARRIVED, text, re.M):
            rp.problem("the check still says that Kafka cannot be read, though it is back")

        print("Round 3d: the check alone, while Telopi refuses what it took before", flush=True)
        rp.Receiver.refuse = 429
        text = guide(platform, f"{rp.address()}:9092", only_check=True)
        rp.Receiver.refuse = None
        if "HTTP status 429" not in text or rp.FAILS not in text or re.search(ARRIVED, text, re.M):
            rp.problem("the check does not say that sending fails now, after data arrived")

        print("Round 4: Kafka is there, Telopi is not", flush=True)
        platform.ingest = f"http://{rp.address()}:1/c-test"
        text = guide(platform, f"{rp.address()}:9092")
        if "Failed to send batch" not in text or NOTHING not in text:
            rp.problem("the check does not say that nothing about Kafka reached Telopi")
    finally:
        if rp.problems or sys.exc_info()[0]:
            platform.explain("telopi-kafka" if platform.id == "linux" else "alloy-kafka")
        platform.stop()
        rp.run("docker", "rm", "-f", rp.PROMETHEUS, KAFKA, f"{KAFKA}-one", check=False)
    print(f"kafka on {sys.argv[1]}: {len(rp.problems)} problems, {len(rp.received)} requests received")
    for p in rp.problems:
        print(f"  - {p}")
    sys.exit(bool(rp.problems))


if __name__ == "__main__":
    main()
