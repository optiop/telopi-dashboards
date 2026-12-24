# Kafka

What is written to and read from each of your Kafka clusters, whether its
partitions are fully replicated, and how far behind each consumer group is,
from Alloy reading the cluster's metadata and offsets.

## What it collects

Alloy's built-in kafka exporter (`prometheus.exporter.kafka`, the
[kafka exporter](https://github.com/danielqsj/kafka_exporter)) connects to a
broker once a minute, as a Kafka client, and reads the cluster's metadata
and offsets: the brokers, each topic's partitions, their offsets, leaders,
replicas and in-sync replicas, and each consumer group's committed offsets,
lag and members. It reads the topics and groups that `KAFKA_TOPICS` and
`KAFKA_GROUPS` match, and never Kafka's internal topics (`__` and on). Each
cluster is its own `instance`, named after the broker address Alloy
connects to (a broker on the same machine as Alloy, `localhost`, after the
machine and its port), and carries its environment's name in the `cluster`
label.

**How many series.** Per topic of *P* partitions, 4 × *P* + 1 (offsets,
replicas, in-sync replicas and under-replication per partition, and the
partition count); per consumer group, 1, and 2 per topic it reads (offset
and lag, summed over partitions); 1 per broker, and 2 for the cluster. A cluster of 50 topics
of 12 partitions, read by 20 groups of 5 topics each, sends about 2,700.
Alloy drops the other per-partition series the exporter makes (leaders,
oldest offsets, and each group's offset and lag per partition), which
nothing here reads. To send fewer, narrow `KAFKA_TOPICS` and
`KAFKA_GROUPS`.

The **Kafka** dashboard shows brokers, topics and partitions, messages in
by topic and consumed by group, the lag and members of each consumer group,
and replication.

It reads no broker internals. For the brokers' heap, garbage collection
and threads, run the JMX exporter's agent on them and use the JVM
integration; their request rates are not covered.

## What you need

- Kafka 2.x or later (ZooKeeper or KRaft), and
  [Grafana Alloy](https://grafana.com/docs/alloy/latest/set-up/install/) on
  a machine that can reach a broker.
- A broker's address, for `KAFKA_ADDRESS`, such as `localhost:9092`.
- Which topics and consumer groups to read, as regular expressions, for
  `KAFKA_TOPICS` and `KAFKA_GROUPS`: `.*` for all, or `orders|billing.*`.
- On a cluster with ACLs, a principal that may only describe the cluster,
  its topics and its groups, which is all the exporter does:

  ```sh
  kafka-acls.sh --bootstrap-server localhost:9092 --add --allow-principal User:telopi --operation Describe --cluster
  kafka-acls.sh --bootstrap-server localhost:9092 --add --allow-principal User:telopi --operation Describe --topic '*'
  kafka-acls.sh --bootstrap-server localhost:9092 --add --allow-principal User:telopi --operation Describe --group '*'
  ```

  With SASL or TLS, see *If Kafka wants a login* below.
- An ingest key from the Ingest keys page of the Telopi portal. Its username
  is in the snippet; set its password in the environment variable
  `TELOPI_PASSWORD` of the Alloy service (for systemd, in
  `/etc/default/alloy`).
- The environment's name, for `ENVIRONMENT`.

## Set it up: an Alloy of its own

Do not add this code to the `config.alloy` you already have. Alloy does not
start while it cannot reach Kafka, so one wrong address, or Kafka being down
when the machine restarts, would stop everything that Alloy sends. Below,
a second, small Alloy reads only Kafka. When Kafka cannot be reached, only
Kafka's numbers are missing, and that Alloy tries again until Kafka answers.

You need an Alloy that already sends to Telopi, from **Connect** in the
portal. First copy the code to an editor and fill in `KAFKA_ADDRESS`,
`KAFKA_TOPICS`, `KAFKA_GROUPS` and `ENVIRONMENT`.

Is Kafka's code in your `config.alloy` already? Take it out there and restart
Alloy, then follow these steps.

### On a Linux machine

**1.** Save the filled-in code as `/etc/alloy/kafka.alloy`, for example with
`sudo nano /etc/alloy/kafka.alloy`.

**2.** Start the second Alloy. It uses the password you already gave the
first one. Run this again after you change the code:

```bash
sudo tee /etc/systemd/system/telopi-kafka.service >/dev/null <<'UNIT'
[Unit]
Description=Telopi: an Alloy that reads only Kafka
Wants=network-online.target
After=network-online.target
StartLimitInterval=0

[Service]
User=alloy
EnvironmentFile=/etc/default/alloy
EnvironmentFile=-/etc/default/telopi-kafka
PermissionsStartOnly=true
ExecStartPre=/usr/bin/install -d -o alloy -g alloy /var/lib/telopi-kafka
ExecStart=/usr/bin/alloy run --server.http.listen-addr=127.0.0.1:12346 --storage.path=/var/lib/telopi-kafka /etc/alloy/kafka.alloy
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
sudo chmod 644 /etc/alloy/kafka.alloy
sudo systemctl daemon-reload
sudo systemctl enable telopi-kafka
sudo systemctl restart telopi-kafka
```

**3.** Check it:

```bash
echo "Checking in two minutes."
sudo true && sleep 120 && if curl -fs --noproxy '*' http://127.0.0.1:12346/-/ready >/dev/null; then
  kafka="$(curl -s --noproxy '*' --max-time 10 http://127.0.0.1:12346/api/v0/component/prometheus.exporter.kafka.kafka/metrics | grep '^kafka_brokers ')"; sleep 1
  sudo journalctl -u telopi-kafka --since "2 minutes ago" --no-pager | grep -E "level=error|HTTP status 40[13]|Failed to send batch" || echo "Alloy's log shows no error."
  { echo "$kafka"; sudo journalctl -u telopi-kafka --since "20 seconds ago" --no-pager; curl -s --noproxy '*' http://127.0.0.1:12346/metrics; } |
  awk '
    /^kafka_brokers / { answered = 1 }
    /level=error.*prometheus[.]exporter[.]kafka/ { unread = 1 }
    /^prometheus_remote_storage_samples_total[{].*remote_write[.]kafka"/ { seen = 1; sent += $NF }
    /^prometheus_remote_storage_samples_retried_total[{].*remote_write[.]kafka"/ { sent -= $NF }
    /^prometheus_remote_storage_samples_failed_total[{].*remote_write[.]kafka"/ { sent -= $NF; failed += $NF }
    /^prometheus_remote_storage_samples_pending[{].*remote_write[.]kafka"/ { pending += $NF }
    /^prometheus_remote_storage_queue_highest_sent_timestamp_seconds[{].*remote_write[.]kafka"/ { ended += $NF }
    END {
      if (ended == 0 || (sent <= failed && sent <= pending)) sent = 0
      if (seen == 0) print "COULD NOT CHECK whether it reaches Telopi. Look at the Kafka dashboard in your Grafana."
      else if (sent <= 0) print "NOTHING ABOUT KAFKA HAS REACHED TELOPI. An error above is the reason. No error? Start the second Alloy again, then check again."
      else if (unread || answered == 0) printf "KAFKA COULD NOT BE READ just now, or only in part. An error above is the reason. No error? Kafka took longer than 10 seconds. Telopi has %d metric values from before.\n", sent
      else printf "Telopi has received your Kafka data: %d metric values since this Alloy started. Kafka was read just now.\n", sent
    }'
else
  echo "Alloy cannot read Kafka. Everything else is still sent. The reason:"
  sudo journalctl -u telopi-kafka --since "2 minutes ago" --no-pager | grep -o "Error: .*" | grep -v "initial load" | tail -n 1 | grep . || echo "no answer yet"
fi
```

### With Docker Compose

**1.** Save the filled-in code as `kafka.alloy` in the folder `telopi-alloy`,
beside `compose.yaml`.

**2.** Save this as `compose.override.yaml` in the same folder. Docker Compose
reads it together with `compose.yaml`:

```yaml
services:
  alloy-kafka:
    image: grafana/alloy:v1.23.0
    restart: unless-stopped
    command: run --server.http.listen-addr=127.0.0.1:12398 --storage.path=/var/lib/alloy/data /etc/alloy/config.alloy
    env_file: .env
    network_mode: host
    volumes:
      - ./kafka.alloy:/etc/alloy/config.alloy:ro
```

**3.** In that folder, start it. Run this again after you change the code:

```bash
docker compose up -d --force-recreate alloy-kafka
```

**4.** Check it, in the same folder:

```bash
echo "Checking in two minutes."
docker compose ps alloy-kafka && sleep 120 && if curl -fs --noproxy '*' http://127.0.0.1:12398/-/ready >/dev/null; then
  kafka="$(curl -s --noproxy '*' --max-time 10 http://127.0.0.1:12398/api/v0/component/prometheus.exporter.kafka.kafka/metrics | grep '^kafka_brokers ')"; sleep 1
  docker compose logs --since 2m alloy-kafka | grep -E "level=error|HTTP status 40[13]|Failed to send batch" || echo "Alloy's log shows no error."
  { echo "$kafka"; docker compose logs --since 20s alloy-kafka; curl -s --noproxy '*' http://127.0.0.1:12398/metrics; } |
  awk '
    /^kafka_brokers / { answered = 1 }
    /level=error.*prometheus[.]exporter[.]kafka/ { unread = 1 }
    /^prometheus_remote_storage_samples_total[{].*remote_write[.]kafka"/ { seen = 1; sent += $NF }
    /^prometheus_remote_storage_samples_retried_total[{].*remote_write[.]kafka"/ { sent -= $NF }
    /^prometheus_remote_storage_samples_failed_total[{].*remote_write[.]kafka"/ { sent -= $NF; failed += $NF }
    /^prometheus_remote_storage_samples_pending[{].*remote_write[.]kafka"/ { pending += $NF }
    /^prometheus_remote_storage_queue_highest_sent_timestamp_seconds[{].*remote_write[.]kafka"/ { ended += $NF }
    END {
      if (ended == 0 || (sent <= failed && sent <= pending)) sent = 0
      if (seen == 0) print "COULD NOT CHECK whether it reaches Telopi. Look at the Kafka dashboard in your Grafana."
      else if (sent <= 0) print "NOTHING ABOUT KAFKA HAS REACHED TELOPI. An error above is the reason. No error? Start the second Alloy again, then check again."
      else if (unread || answered == 0) printf "KAFKA COULD NOT BE READ just now, or only in part. An error above is the reason. No error? Kafka took longer than 10 seconds. Telopi has %d metric values from before.\n", sent
      else printf "Telopi has received your Kafka data: %d metric values since this Alloy started. Kafka was read just now.\n", sent
    }'
else
  echo "Alloy cannot read Kafka. Everything else is still sent. The reason:"
  docker compose logs --since 5m alloy-kafka | grep -o "Error: .*" | grep -v "initial load" | tail -n 1 | grep . || echo "no answer yet"
fi
```

### In Kubernetes

**1.** Save the filled-in code as `kafka.alloy`. `KAFKA_ADDRESS` is Kafka's
address in the cluster, such as `kafka.shop.svc:9092`, not `localhost`.

**2.** In the same folder, install the second Alloy. It uses the Secret
`telopi-alloy` you already made. Run this again after you change the code:

```bash
kubectl --namespace telopi create configmap telopi-alloy-kafka --from-file=config.alloy=kafka.alloy \
  --dry-run=client -o yaml | kubectl apply -f -
helm upgrade --install alloy-kafka grafana/alloy --namespace telopi \
  --set controller.type=deployment \
  --set controller.replicas=1 \
  --set crds.create=false \
  --set alloy.configMap.create=false \
  --set alloy.configMap.name=telopi-alloy-kafka \
  --set alloy.configMap.key=config.alloy \
  --set 'alloy.envFrom[0].secretRef.name=telopi-alloy' \
  --set 'alloy.envFrom[1].secretRef.name=telopi-alloy-kafka' \
  --set 'alloy.envFrom[1].secretRef.optional=true'
kubectl --namespace telopi rollout restart deployment/alloy-kafka
```

**3.** Check it:

```bash
if kubectl --namespace telopi rollout status deployment/alloy-kafka --timeout=2m; then
  sleep 90
  kafka="$(kubectl --namespace telopi exec deployment/alloy-kafka -c alloy -- timeout 10 bash -c 'exec 3<>/dev/tcp/127.0.0.1/12345; printf "GET /api/v0/component/prometheus.exporter.kafka.kafka/metrics HTTP/1.0\r\n\r\n" >&3; cat <&3' 2>/dev/null | grep '^kafka_brokers ')"; sleep 1
  kubectl --namespace telopi logs deployment/alloy-kafka -c alloy --since=2m | grep -E "level=error|HTTP status 40[13]|Failed to send batch" || echo "Alloy's log shows no error."
  { echo "$kafka"; kubectl --namespace telopi logs deployment/alloy-kafka -c alloy --since=20s; kubectl --namespace telopi exec deployment/alloy-kafka -c alloy -- bash -c 'exec 3<>/dev/tcp/127.0.0.1/12345; printf "GET /metrics HTTP/1.0\r\n\r\n" >&3; cat <&3'; } |
  awk '
    /^kafka_brokers / { answered = 1 }
    /level=error.*prometheus[.]exporter[.]kafka/ { unread = 1 }
    /^prometheus_remote_storage_samples_total[{].*remote_write[.]kafka"/ { seen = 1; sent += $NF }
    /^prometheus_remote_storage_samples_retried_total[{].*remote_write[.]kafka"/ { sent -= $NF }
    /^prometheus_remote_storage_samples_failed_total[{].*remote_write[.]kafka"/ { sent -= $NF; failed += $NF }
    /^prometheus_remote_storage_samples_pending[{].*remote_write[.]kafka"/ { pending += $NF }
    /^prometheus_remote_storage_queue_highest_sent_timestamp_seconds[{].*remote_write[.]kafka"/ { ended += $NF }
    END {
      if (ended == 0 || (sent <= failed && sent <= pending)) sent = 0
      if (seen == 0) print "COULD NOT CHECK whether it reaches Telopi. Look at the Kafka dashboard in your Grafana."
      else if (sent <= 0) print "NOTHING ABOUT KAFKA HAS REACHED TELOPI. An error above is the reason. No error? Start the second Alloy again, then check again."
      else if (unread || answered == 0) printf "KAFKA COULD NOT BE READ just now, or only in part. An error above is the reason. No error? Kafka took longer than 10 seconds. Telopi has %d metric values from before.\n", sent
      else printf "Telopi has received your Kafka data: %d metric values since this Alloy started. Kafka was read just now.\n", sent
    }'
else
  echo "Alloy cannot read Kafka. Everything else is still sent. The reason:"
  newest="$(kubectl --namespace telopi get pods --selector app.kubernetes.io/instance=alloy-kafka --sort-by=.metadata.creationTimestamp --output name | tail -n 1)"
  kubectl --namespace telopi logs "$newest" -c alloy | grep -o "Error: .*" | grep -v "initial load" | tail -n 1 | grep . || echo "no answer yet"
fi
```

### What the last line means

The check lets the second Alloy read Kafka once more, and asks it how much
Telopi has taken from it.

- **Telopi has received your Kafka data:** all is well. The cluster shows on
  the dashboard within a few minutes.
- **KAFKA COULD NOT BE READ just now, or only in part:** it worked before. Is
  Kafka running? The table explains the error above. An error that names one
  topic or group concerns only that one; the rest still arrives.
- **NOTHING ABOUT KAFKA HAS REACHED TELOPI:** Alloy reads Kafka, but nothing
  arrives. `401` in a line above means a wrong username or password: run the
  steps of **Connect** again, then start the second Alloy again. `Failed to
  send batch` with no HTTP status means a firewall blocks HTTPS to Telopi.
- **Alloy cannot read Kafka:** the line after it gives the reason. The table
  says what to do.

### What the reason means

| It says | What is wrong, and what to do |
| --- | --- |
| `no such host` | The name in `KAFKA_ADDRESS` does not exist, or this machine does not know it. Check the spelling. |
| `connection refused` | The machine is there, but Kafka does not listen on that port. Is Kafka running, and is the port right? |
| `i/o timeout` or `no answer yet` | Nothing answers. The address is wrong, or a firewall is in between. Let this machine reach Kafka's port. |
| `EOF` or something about `tls`, `SASL` or `authentication` | Kafka answers but does not let Alloy in. It wants a login or an encrypted connection: see below. |
| Anything else, with a line number such as `kafka.alloy:6:1` | The code has a mistake at that line, here line 6. Compare it with the code in the portal. |

Correct the code or Kafka. If you changed the code, start the second Alloy
again. If you did not, wait a few minutes: it tries again by itself. Once it
reads Kafka, the cluster shows on the dashboard within a few minutes.

### If Kafka wants a login

In the code, add these lines below `kafka_uris`, with your user name. Add
`use_tls = true` if the connection is encrypted; the
[reference](https://grafana.com/docs/alloy/latest/reference/components/prometheus/prometheus.exporter.kafka/)
lists the other ways to log in:

```alloy
  use_sasl       = true
  sasl_mechanism = "scram-sha512"
  sasl_username  = "telopi"
  sasl_password  = sys.env("KAFKA_PASSWORD")
```

The password never goes in the code. Put it in a file with a text editor, then
start the second Alloy again.

- **Linux:** in `/etc/default/telopi-kafka`, the line
  `KAFKA_PASSWORD='your-password'`. Then
  `sudo chmod 600 /etc/default/telopi-kafka`.
- **Docker Compose:** in `kafka.env` beside `compose.yaml`, the line
  `KAFKA_PASSWORD='your-password'`. Then `chmod 600 kafka.env`, and write
  `env_file: [.env, kafka.env]` in `compose.override.yaml`.
- **Kubernetes:** in `kafka.env`, the line `KAFKA_PASSWORD=your-password`,
  here without quotes. Then run this, and delete the file:

  ```bash
  kubectl --namespace telopi create secret generic telopi-alloy-kafka --from-env-file=kafka.env \
    --dry-run=client -o yaml | kubectl apply -f -
  ```

### A second Kafka cluster

Do the same again with `kafka-2` in place of `kafka` in every name, and, on
Linux and Docker, another port than 12346 or 12398. With Docker Compose, add
the second service to the same `compose.override.yaml`, below the first.

## Alerts

| Alert | Fires when | Threshold you can change |
| --- | --- | --- |
| KafkaSilent | A cluster that sent in the last hour has sent nothing for a while: its brokers, or the Alloy that reads them, are down or cannot be reached | `silent_for`, 5 minutes |
| KafkaBrokerLost | The cluster has fewer brokers than at any time in the last hour, for 5 minutes | |
| KafkaUnderReplicatedPartitions | A topic has partitions with fewer in-sync replicas than replicas, for 5 minutes | |
| KafkaConsumerLagHigh | A consumer group has been many messages behind on a topic for all of the last 30 minutes, and is not catching up | `consumer_lag`, 1000 messages |

## Source and licence

The replication and consumer lag alerts are adapted from grafana/jsonnet-libs'
[kafka-observ-lib](https://github.com/grafana/jsonnet-libs/tree/master/kafka-observ-lib)
(Apache-2.0): the ones that read the kafka exporter's metrics, grouped by
environment, with thresholds you can change. The other alerts, the
dashboard and this snippet are written for Telopi in this repository.
Apache-2.0, as the repository.
