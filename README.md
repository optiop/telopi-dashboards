# Telopi dashboards

The dashboards every [Telopi](https://telopi.com) customer gets in their own
Grafana. Change one here, and once the change is merged to `main`, every
customer's Grafana shows it.

It is public on purpose: the dashboards hold queries and layout, nothing of a
customer's, and anyone can read them.

## How they reach customers

Each customer's Grafana reads this repository through Grafana's
[Git Sync](https://grafana.com/docs/grafana/latest/as-code/observability-as-code/provision-resources/intro-git-sync/):
one read-only connection per dashboard set the customer has, to `main`, over
plain git, polled every five minutes. Each set is a folder in their Grafana.

- **Read-only.** Grafana refuses to save over or delete a dashboard that comes
  from here. A customer who wants a variant uses *Save as* into a folder of
  their own, and no later change here touches their copy.
- **Every five minutes.** A merge to `main` reaches every customer within five
  minutes, and so does a mistake. Undo one by reverting it; the revert arrives
  the same way.

Not connected yet: customers' Grafanas still get these dashboards from the
platform's own chart, which holds a copy of this repository's. A daily job
there opens a pull request that copies what changed here, new sets included,
and customers get it with the platform's next release. So until Git Sync is
connected, a dashboard merged here reaches nobody by itself, while an
integration's tile shows within minutes: release the platform soon after
adding one, or its tile links to a dashboard that is not there yet.

## The sets

| Folder | Dashboards | A customer has it when |
| --- | --- | --- |
| [`website/`](website) | Website: page views, visits, JavaScript errors, Core Web Vitals, the slowest and most visited pages, where visitors come from, browsers and devices, and visitors' countries (only where Telopi turned that on, or the site sends its visitors' time zone), from the browser telemetry their sites send | their sites send browser telemetry |
| [`uptime/`](uptime) | Uptime: which checked sites are up, their availability and response time | Telopi checks their sites |
| [`nodes/`](nodes) | Machines: CPU, load, memory, disks and network of each machine, one row per machine and graphs over time | always: every customer's Grafana has it, and it fills once their machines send the Prometheus node exporter's metrics or Alloy's unix exporter's (Alloy's Kubernetes monitoring includes it) |
| [`kubernetes/`](kubernetes) | Kubernetes: clusters (first what is wrong now: containers that crash, pods that cannot start, out of memory, restarts, each with its reason; then one row per environment with nodes, pods, CPU and memory requested and used; earlier crashes, namespaces, nodes, volumes) and Kubernetes: workloads (each Deployment, StatefulSet and DaemonSet with the pods it wants and has, containers that cannot start or ran out of memory, CPU and memory against requests and limits, jobs), Kubernetes: pods (one pod: phase, its containers with state, last stop reason, restarts, requests and limits; CPU, memory, throttling and network over time), Kubernetes: nodes (nodes ready and under pressure, pod slots used, CPU and memory requested against used, each node's pods, the busiest pods, the kubelet), Kubernetes: volumes (each PersistentVolumeClaim: phase, capacity, used, inodes, growth per day and days until full), Kubernetes: control plane (the API server's requests, errors, latency and busiest resources; CoreDNS's requests, response codes, cache and latency) | always, but for control plane: every customer's Grafana has it, and it fills once a cluster sends kube-state-metrics (and, for usage, cAdvisor's and the kubelet's metrics), as Grafana's Kubernetes monitoring chart and Alloy send them. Control plane is only in Telopi's own Grafanas: what Connect sets up does not send its data |
| [`traces/`](traces) | Services: each service's requests per second, the share that fail and its duration (p50, p95, p99), with its slowest and most-failing operations, a coloured tile per service and the warnings and errors they log, from the logs and the span metrics Telopi writes from their traces. A service is its OpenTelemetry `service.name`; its environment is the resource attribute `deployment.environment.name` (`OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=<name>`), which the platform writes as the `cluster` label | always, and it fills once a service sends traces |
| [`postgresql/`](postgresql) | PostgreSQL: servers up, connections against `max_connections`, transactions, rows, cache hit ratio, deadlocks, locks, the longest transaction and each database's size | always, and it fills once Alloy's postgres exporter sends (the PostgreSQL integration) |
| [`redis/`](redis) | Redis: instances up, clients, memory against `maxmemory`, commands per second, hit ratio, the busiest and slowest commands, evictions and keys | always, and it fills once Alloy's redis exporter sends (the Redis integration) |
| [`nginx/`](nginx) | Nginx: servers up, requests per second and per connection, connections by state, dropped connections | always, and it fills once the NGINX Prometheus exporter sends (the Nginx integration) |
| [`mysql/`](mysql) | MySQL: servers up, connections, queries per second, the busiest statements, slow queries, the InnoDB buffer pool, rows and traffic | always, and it fills once Alloy's mysql exporter sends (the MySQL integration) |
| [`kafka/`](kafka) | Kafka: brokers, topics and partitions, messages in by topic and consumed by group, consumer group lag and members, replication | always, and it fills once Alloy's kafka exporter sends (the Kafka integration) |
| [`rabbitmq/`](rabbitmq) | RabbitMQ: nodes up, messages per second and in queues, unroutable and dead-lettered messages, connections, alarms, memory, disk and file descriptors | always, and it fills once RabbitMQ's Prometheus plugin sends (the RabbitMQ integration) |
| [`jvm/`](jvm) | JVM: processes up, heap against its maximum, memory pools, time in GC and collections, threads and CPU | always, and it fills once a Java process sends the Prometheus JMX exporter's metrics (the JVM integration) |
| [`nodejs/`](nodejs) | Node.js: processes up, event loop lag, restarts, handles and requests, heap, process memory, time in GC and collections, CPU | always, and it fills once a Node.js process sends prom-client's default metrics (the Node.js integration) |

An **environment** is a Kubernetes cluster, or any machines, that send to the
customer's one Grafana under one name: the `cluster` label Alloy sets, which is
the name the customer gives it in the Telopi portal. For traces it is the
resource attribute `deployment.environment.name`, which the platform's Tempo
writes into the span metrics as the same `cluster` label. A dashboard whose data has
it starts with an *Environment* variable over it, All by default; a series
without the label still shows under All.

**Deploys** show on Kubernetes, Machines and each integration's dashboard as
an annotation, on by default: each deploy event Telopi writes into the
customer's Loki from a deploy source (the GitHub, GitLab and Argo CD
integrations), `{service_name="telopi-deploys"}`, with its service and status
as the title and the deploy's title as the text. It follows the Environment
variable through the event's `environment` label: the environment set on the
deploy source in the portal, the same name as the `cluster` label. Under one
environment it shows that environment's deploys; under All, every deploy.

A new set is a new folder. It reaches customers once the platform knows which
customers have it, so add the folder and the platform's change together.

## Rules for a dashboard

[`scripts/check.py`](scripts/check.py) checks each of these:

- **One file per dashboard, in its set's folder:** `<set>/<name>.json`, as
  Grafana's *Export > Export as JSON* writes it, with *Export for sharing
  externally* off: that option replaces the datasources with inputs Git Sync
  does not fill in.
- **A fixed `uid`,** unique in the repository, 40 characters at most. It is in
  every link to the dashboard and in every customer's copy, so it never
  changes once merged.
- **No `id`.** Each Grafana numbers its own dashboards.
- **Only the datasources every customer has,** by uid: `gaas-mimir`
  (Prometheus: metrics, the uptime probes and the span metrics from traces),
  `gaas-loki` (logs) and `gaas-tempo` (traces), or a dashboard variable such
  as `${datasource}`.
- **Rates read at least four scrapes.** Alloy scrapes every minute, so every
  query with `$__rate_interval` sets its *Min step* to `1m` (`"interval": "1m"`
  on the target): Grafana then takes a minute as the scrape interval, and a
  rate's window holds enough points. Without it Grafana assumes 15 seconds
  and the graph is empty.
- **Empty looks empty.** A customer sees a dashboard before its data. A stat's
  base colour is `text` and its first real step starts at 0, so "No data" is
  never green or red; and it never shows `0` for no data. A count that may be
  0 says so in its query: `sum(<metric> == bool 0)`, not `count(<metric> == 0)`.
  Where only `or vector(0)` will do, AND it with the source's own metric:
  `(… or vector(0)) and on() (count(<metric>) > 0)`.
- **Empty says why.** A chart or table's *No value* text tells a customer what
  to do (`No data yet? In the Telopi portal, open Integrations > Redis.`), or
  that the setup does not send this. Grafana also puts a table's text in each
  empty cell, so a table has an override of every column with *No value* `-`.
- **Plain words.** A title says what the number means to someone who does not
  run the system; the technical name goes in the description. A stat's title
  fits a laptop: about 17 characters where it is a sixth of the width.
- **It works for every customer.** One `main` serves them all: a panel that
  needs telemetry not every customer sends yet waits until they do.
- **Status colours by name.** Good, warning and bad are Grafana's named
  colours `green`, `orange` and `red`, which Grafana shades for its light
  and its dark theme; a hex value is one shade in both and reads pale in the
  light theme. Telopi's blue (`#4e80ee`) is the one hex colour, for a plain
  series.

## Changing a dashboard

1. Edit it in a Grafana that has the three datasources, then export it over the
   file, or edit the JSON.
2. Run the checks (below).
3. Open a pull request to `main`. CI runs the same checks, and a reviewer
   looks at the dashboard itself, not only the JSON.

## Alert rules

[`alerts/`](alerts) holds the alert rules every customer gets beside their
dashboards (Telopi's ADR-0045): one folder per set, one rule group per set.
The file's name says which ruler evaluates it, per customer, over that
customer's data only: `mimir.yaml` (PromQL, over metrics, the uptime probes
and the span metrics from traces) or `loki.yaml` (LogQL, over logs and the
browser telemetry).

| Set | Alerts |
| --- | --- |
| [`uptime/`](alerts/uptime/mimir.yaml) | A checked site down; its certificate expiring |
| [`website/`](alerts/website/loki.yaml) | JavaScript errors; Largest Contentful Paint, Interaction to Next Paint or Cumulative Layout Shift turning poor |
| [`traces/`](alerts/traces/mimir.yaml) | A service failing its requests, or slow |
| [`logs/`](alerts/logs/loki.yaml) | A service logging many errors |
| [`deploys/`](alerts/deploys/loki.yaml) | A deploy that failed, from any deploy source (GitHub, GitLab, Argo CD); Argo CD's degraded is collected but does not alert |
| [`machines/`](alerts/machines/mimir.yaml) | A machine that stopped sending; its disk, memory or CPU nearly used up |
| [`kubernetes/`](alerts/kubernetes/mimir.yaml) | A pod crash-looping, unable to pull its image or not starting; a Deployment, StatefulSet or DaemonSet short of pods; a container killed for memory; a failed job; a node not ready; a volume nearly full; a container held back by its CPU limit |
| [`postgresql/`](alerts/postgresql/mimir.yaml) | A server down; its connections nearly used up; deadlocks; a replica falling behind |
| [`redis/`](alerts/redis/mimir.yaml) | An instance down; its memory nearly full; connections refused; a replica that lost its primary |
| [`nginx/`](alerts/nginx/mimir.yaml) | A server down; dropping connections |
| [`mysql/`](alerts/mysql/mimir.yaml) | A server down; its connections nearly used up; a replica stopped or falling behind |
| [`kafka/`](alerts/kafka/mimir.yaml) | A cluster that stopped sending; a broker that left; under-replicated partitions; a consumer group far behind |
| [`rabbitmq/`](alerts/rabbitmq/mimir.yaml) | A node down; publishers blocked by a memory or disk alarm; memory or file descriptors nearly used up |
| [`jvm/`](alerts/jvm/mimir.yaml) | A process down; its heap nearly full; much time in GC; deadlocked threads |
| [`nodejs/`](alerts/nodejs/mimir.yaml) | A process down; its event loop running late; restarting again and again |

Not connected yet: the platform's reconciler, which writes each set into each
customer's rulers every five minutes, in a namespace of its own (`telopi`),
comes next. Then, as for the dashboards, a merge to `main` reaches every
customer, and so does a mistake.

### Thresholds

A set's `thresholds` name the values a customer may change in the Telopi
portal, each with its default and what it means; a rule says `${name}` where
the value goes. The platform puts each customer's value in, or the default.

### Rules for a rule

[`scripts/check_alerts.py`](scripts/check_alerts.py) checks each of these:

- **Every rule is an alert,** with a `severity` label, `critical` or
  `warning`, and a `summary` annotation: the portal lists it, and the mail
  and the Slack message lead with it.
- **Alert names are unique** across the sets, and each set has one group,
  named after its folder.
- **Every `${name}` is one of the set's thresholds,** and every threshold is
  used. A default is a number or a duration such as `5m`.
- **Mimir or Loki takes it,** with every threshold at its default: promtool
  parses each Mimir set, and a Loki of the platform's version, with the
  platform's ruler settings ([`scripts/loki-check.yaml`](scripts/loki-check.yaml)),
  takes each Loki set through its ruler API.

And one the check cannot: **a rule works for every customer,** firing on a
real problem and never on a customer who sends none of that telemetry (no
`absent()`). Before a new rule reaches customers it runs on Telopi's own
tenants for a week without paging anyone.

## Integrations

[`integrations/`](integrations) is the catalog the Telopi portal's
**Integrations** page shows (Telopi's ADR-0058): one tile per technology a
customer can send, with how to send it, its dashboards and its alerts. The
platform reads it from `main` as it reads the alert sets, every few minutes,
so a tile ships with its merge, without a platform release. Not connected
yet: the platform reads it, and takes its list of alert sets from it, from
its next release; until then the alert sets are listed in the platform too.

An integration is a folder `integrations/<id>/`, listed in
[`integrations/index.yaml`](integrations/index.yaml), with three files:

| File | What it is |
| --- | --- |
| `integration.yaml` | The manifest: the tile, its check, its sets and its settings (below) |
| `alloy.alloy` | The Alloy snippet the customer adds, with placeholders the portal fills or names |
| `README.md` | Its docs, which the portal shows on the tile's Install tab |

Its dashboards are a set folder at the root (`<set>/*.json`) and its alerts a
set in `alerts/<set>/`, exactly as every set above: an integration names
them, it does not hold them.

### The manifest

```yaml
id: redis                   # the folder's name: lower-case letters, digits and _
name: Redis                 # what the tile says, at most 40 characters
category: database          # database, queue, web_server, runtime, infrastructure, website or deploys
description: Memory, clients, commands and keys of each Redis.   # one line, at most 160 characters
signals: [metrics]          # some of metrics, logs, traces
check:                      # does the tenant receive it? Data in the last hour means yes
  datasource: mimir         # mimir (PromQL) or loki (LogQL)
  query: group(max_over_time(redis_up[1h]))
install: alloy              # alloy: alloy.alloy is the snippet; telopi: no snippet, the README says how (a portal page or Telopi sets it up)
dashboards:                 # not for a deploy source: every dashboard of its set's folder, by uid, with its title
  - uid: telopi-redis
    title: Redis
alerts: alerts/redis/mimir.yaml   # optional: its alert set's file
settings:                   # optional: the snippet's own ${NAME} placeholders, which the customer fills
  - name: REDIS_ADDRESS
    description: Where Redis listens, host and port.
    example: localhost:6379
env:                        # optional: what the snippet reads with sys.env("NAME"), besides TELOPI_PASSWORD: a secret, or where a container mounts the host
  - name: REDIS_PASSWORD
    description: The password of a Redis user that may run INFO.
```

- **The check** runs as an instant query against the customer's own Mimir or
  Loki, with its own login, and the tile says *Receiving data* when it returns
  anything. It looks over the last hour (`[1h]`), so a tile does not flicker
  between scrapes: `group(max_over_time(<a metric every target has>[1h]))` for
  metrics, `sum(count_over_time({<its streams>}[1h]))` for logs. A deploy
  source's (category `deploys`) may look over the last week (`[7d]`) instead:
  deploys are rare, and an hour would drop its tile back to *Not set up*.
- **A tile's state** is *Not set up*, *Receiving data* (the check returns
  data) or *Alerts on* (that, and the customer has its alert set on).
- **A set with no tile** (the `traces`, `logs` and `deploys` alert sets, which
  apply to whatever a customer sends) is an integration too, so the platform finds it:
  `id`, `name`, `hidden: true` and `alerts`, nothing else, and no snippet.

### The snippet

`alloy.alloy` is a whole piece of Alloy configuration a customer adds beside
their own (Alloy reads every `.alloy` file of a directory as one), sending
straight to their Telopi stack:

- **`${INGEST_URL}` and `${USERNAME}`** are filled by the portal with the
  stack's ingest address and the username of the ingest key the customer
  picks. Every snippet uses both.
- **The password is never a placeholder:** the snippet reads it with
  `sys.env("TELOPI_PASSWORD")`, and the customer sets that variable on the
  machine. Any other secret (a database password, a DSN with one) is read the
  same way and declared under `env`.
- **`${NAME}`** of the manifest's `settings` is a value the customer fills: an
  address, a port, an environment's name. Upper-case, inside a string, never a
  secret. Its `example` is what the check validates the snippet with.
- **Every component is labelled `<id>` or `<id>_<something>`**
  (`prometheus.remote_write "redis"`, `prometheus.scrape "redis_exporter"`),
  so any number of snippets share one Alloy without a clash. Each sends with
  a writer of its own (`prometheus.remote_write`, `loki.write`), to
  `${INGEST_URL}/mimir/api/v1/push` for metrics and
  `${INGEST_URL}/loki/loki/api/v1/push` for logs, and sets the `cluster`
  external label to the environment's name where its dashboards group by it.
- Scrape every minute (`scrape_interval = "60s"`): the dashboards' rates
  assume it.

### The README

The portal shows it on the tile's Install tab, so it is written for the
customer. It has these headings, which the check looks for:

- `## What it collects`: the metrics or logs, and what the dashboards show.
- `## What you need`: what the customer sets up on their side (an exporter,
  a read-only database user, a status page) and where the snippet goes.
- `## Alerts` (where it has an alert set): each alert, when it fires and the
  threshold the customer can change.
- `## Source and licence`: where the dashboards and alerts come from and
  their licence. Content forked from a mixin keeps its licence (Apache-2.0
  ones, from `grafana/jsonnet-libs` or the exporter's own) and names it here;
  nothing comes from a Grafana Cloud stack or from content whose licence
  forbids a hosted service.

Tiles show names, never logos.

### Adding an integration

1. Add its dashboards as a set folder and its alerts as `alerts/<set>/`, by
   the rules above, if it has them.
2. Add `integrations/<id>/` with the three files, and `<id>` to
   `integrations/index.yaml`.
3. Send it yourself: run the snippet against a stack, see the check's query
   return data and the dashboards fill.
4. Run the checks (below) and open a pull request. A tile without a working
   check, dashboards and alerts does not ship (ADR-0058).

[`scripts/check_integrations.py`](scripts/check_integrations.py) checks each
manifest field above, that the index lists each folder once, that the sets it
names exist and its dashboards are their whole folder, the README's headings,
the snippet's placeholders, environment variables and labels, and, given
`--alloy`, that `alloy fmt` parses the snippet and `alloy validate` takes it
with each placeholder at its example.

## Platforms

[`platforms/`](platforms) is what the Telopi portal's **Connect** page shows
(Telopi's ADR-0065): one tile per place the agent runs (Kubernetes, a Linux
machine, Docker), each opening its own steps to copy. The platform
reads it with the integrations, from `main`, so a tile or a fixed step ships
with its merge. A platform is a folder `platforms/<id>/` with one file,
`platform.yaml`, listed in [`platforms/index.yaml`](platforms/index.yaml) in
the order Connect shows the tiles.

```yaml
id: linux                     # the folder's name: lower-case letters, digits and _
name: Linux, EC2 or bare metal  # what the tile says, at most 40 characters
description: Any Linux machine or VM.   # one line, at most 160 characters
status: ready                 # ready, beta (works, less tried; the tile says so), soon (no steps yet) or hidden (below)
guide: integrations/machines/README.md  # a file of this repository or an https URL; required for soon
collects: [machines]          # the integrations whose alloy.alloy the steps embed
steps:                        # none for soon
  - title: Install and start Alloy
    text: Run this on the machine, as a user that may use sudo.
    language: bash            # bash, shell, yaml, alloy or text
    code: |
      cat > /etc/alloy/config.alloy <<'ALLOY'
      ${SNIPPET}
      ALLOY
  - title: Check that it arrived
    text: Within a few minutes See it arrive, on Connect in the portal, shows Arriving for metrics.
    language: bash
    code: systemctl is-active alloy
```

Only a step's `code` is filled, and only with these:

| Placeholder | Filled by |
| --- | --- |
| `${SNIPPET}` | Telopi's API: the `alloy.alloy` of each integration in `collects`, in order. A line of its own, unindented, so the snippet goes in as it is (write it to a file with a quoted heredoc, `<<'ALLOY'`, then point Alloy, a ConfigMap or a volume at the file) |
| `${INGEST_URL}` | Telopi's API: the stack's ingest address, in the code and in the snippets it embeds |
| `${USERNAME}` | The portal: the username of the ingest key the customer picks |
| `${ENVIRONMENT}` | The portal: the environment's name the customer types |

- **The password is asked for, never pasted in a command.** The snippets read
  it with `sys.env("TELOPI_PASSWORD")`. A step asks for it with
  `read -rsp ... TELOPI_PASSWORD </dev/tty` inside a quoted heredoc fed to
  `bash` (so it works from zsh, and the rest of a pasted step is not read as
  the password), and writes it with `printf` or a heredoc, never on a command
  line, to a file only root or the customer reads (mode 600), a Kubernetes
  Secret (`--from-env-file=/dev/stdin`) or a Compose `.env`. So the password
  is in no shell history and no process list, and `${PASSWORD}`, a literal
  or `--from-literal` never appears in a step.
- **The step that asks for the password says at once whether Telopi takes the
  key** (Linux, Docker, Kubernetes): it stops on an empty password or a code
  with no key's username, then sends an empty request to the metrics address.
  A 401 is asked again for a minute, since a new key needs that long.
- **A snippet a platform embeds** uses only `${INGEST_URL}`, `${USERNAME}`
  and `${ENVIRONMENT}`: Connect asks for nothing else.
- **The last step tells whether the data arrived**: its title starts with
  *Check*, and it points at *Arriving* on Connect's *See it arrive* (the
  last step the portal shows under a platform's steps: what reached the
  stack in the last five minutes, per signal) or queries the stack. Ingest
  keys cannot read (ADR-0038), so a step's own `curl` checks the agent's
  status, not the stack.
- **Every step can be run again**, to correct a password or change the
  environment or the key, and the change takes effect: a step that starts
  the agent restarts one that already runs. Alloy sends once a minute, so a
  check waits before it looks, and shows no error from before the last start.
  It also shows Alloy's warnings about data it could not send: a blocked
  network logs no error.
- **No error is not enough**: an Alloy that finds nothing to read logs no
  error and sends nothing. So the check ends with Alloy's own count of what
  the stack took, or says *NOTHING HAS REACHED TELOPI* and what to do. Alloy
  counts each attempt as sent, so the retried and failed ones are taken off,
  and nothing counts until a batch has ended. Where Alloy does not answer,
  it says *COULD NOT CHECK*.
- **What arrived before is not enough either**: on Linux, Docker and
  Kubernetes the check reads the counts twice, 75 seconds apart. If no batch of
  metrics ended in between, or more was refused than taken, it says *SENDING TO
  TELOPI FAILS just now*. Alloy sends metrics once a minute, so a shorter time
  misses a batch, and its log hides a repeated error for a minute, so the log
  is no sign. Logs (Kubernetes) come when a pod writes and are tried again
  after up to five minutes, so there the sign is a batch that has begun and
  not ended. macOS (beta) reads no counts yet: its check shows only the errors.
  `scripts/arrival_check_test.py` runs these steps against made-up counts.
- **It is tried before it is `ready`**: CI runs the Linux (apt and rpm),
  Docker and Kubernetes steps for real (`scripts/run_platform.py`, below);
  a platform it does not run, such as macOS, is tried by hand.
- **`hidden` takes a platform off Connect without losing its steps**: its
  folder stays, the index does not list it, and CI still checks its steps.
  To offer it again, give it its old status and its line in the index.

`scripts/check_integrations.py` checks the platforms too: each field above,
that the index lists each folder once, that `collects` names integrations
with a snippet, the placeholders, the snippet's line (at most one per step),
the password rules, that a `ready`, `beta` or `hidden` platform has steps ending in a
check and that a `soon` one has none and has a guide. It also fills each step
with example values and parses it: `bash -n` for `bash` (and for each
heredoc fed to `bash`), YAML for `yaml`, each `<<'PLIST'` as a property list;
a heredoc holding `${SNIPPET}` has a quoted delimiter and an end, and no code
has a carriage return.

## Checks

```sh
python3 scripts/check_test.py                 # the check's own tests
python3 scripts/check.py --base origin/main   # the rules, and no uid changed
python3 scripts/check_alerts_test.py          # the alert check's own tests (needs PyYAML)
python3 scripts/check_alerts.py               # the alert rules' own rules

# Grafana imports each one: the version customers run, with admin:admin.
docker run -d --name dashboards-check -p 127.0.0.1:3000:3000 grafana/grafana:13.2.1
python3 scripts/check.py --grafana http://127.0.0.1:3000
docker rm -f dashboards-check

# promtool parses each Mimir set, and Loki's ruler takes each Loki set.
docker run -d --name loki-check -p 127.0.0.1:3100:3100 \
  -v "$PWD/scripts/loki-check.yaml:/etc/loki/check.yaml:ro" \
  grafana/loki:3.7.7 -config.file=/etc/loki/check.yaml
python3 scripts/check_alerts.py --loki http://127.0.0.1:3100 \
  --promtool "docker run --rm -v {dir}:/rules --entrypoint promtool prom/prometheus:v3.5.0"
docker rm -f loki-check

# The integrations and the platforms, and Alloy takes each snippet.
python3 scripts/check_integrations_test.py    # the integration check's own tests (needs PyYAML)
python3 scripts/check_integrations.py \
  --alloy "docker run --rm -v {dir}:/snippets grafana/alloy:v1.23.0"

# A platform's steps, run as a customer runs them, against a receiver that checks
# the key: a wrong password, the right one, then another environment's name.
# linux-apt, linux-rpm, docker or kubernetes (only on a kind cluster).
python3 scripts/run_platform.py docker

# The Kafka guide's commands after a platform's steps: with Kafka away, the rest must still arrive.
python3 scripts/run_kafka.py docker
```

[CI](.github/workflows/check.yml) runs all of them on every pull request and on
`main`, except the last two, which [their](.github/workflows/platforms.yml)
[own workflows](.github/workflows/kafka.yml) run when what they try changes.

## Licence

[Apache-2.0](LICENSE), the licence of the mixins much of it is forked from.
Content forked from elsewhere keeps its own licence and says so: an
integration's README names its source and licence under *Source and licence*.
