# Kubernetes

Each cluster's nodes, pods and workloads, what keeps them from running, and
the logs of every pod, from an Alloy that runs in the cluster.

**To install it, go to Connect > Kubernetes in the Telopi portal.** It walks
you through each step with your ingest key and environment filled in, and
shows when the data arrives. The snippet on this page is for a cluster that
already runs Alloy.

## What it collects

Once a minute:

- **kube-state-metrics**: each node with its server type, region and
  condition, each pod with its phase, containers waiting or restarted and
  why, requests and limits, and each Deployment, StatefulSet, DaemonSet and
  Job with the pods it wants and has.
  Only what Telopi's dashboards, alerts and advice read, about a quarter of
  what kube-state-metrics has: some 25 series a pod, not 100. To send more,
  see *Send another metric* below.
- **cAdvisor**, from each node's kubelet: containers' CPU, CPU throttling,
  memory in use and network traffic. Only these, to keep the series few.
- **The kubelet**: how full each persistent volume is.

And as they are written:

- **Logs** of every container of every pod, with the labels `namespace`,
  `pod`, `container` and `app` (the pod's `app.kubernetes.io/name` label,
  else its `app` label, else the container's name). Loki takes `app` as the
  service's name, so the alert for a service that logs many errors covers
  each app. Find them in Grafana's Explore, under Loki, with
  `{cluster="production", namespace="shop"}`.

**Before you send logs.** Alloy sends every line as your apps write it, from
every namespace, `kube-system` included. Telopi does not remove passwords,
tokens or personal data from them, and everyone who can open your Grafana can
read them. Fix an app that logs a secret, or leave its namespace out with the
`drop` rule in the snippet's comment. Logs count towards your plan's GB of logs a
month: the portal's Usage page shows how much you send.

Every series and every log line carries the cluster's name in the `cluster`
label, which is the environment's name in Telopi. The **Kubernetes:
clusters** dashboard has one row per environment (nodes, pods, restarts, CPU
and memory requested and used) and what is wrong now; **Kubernetes:
workloads** has each workload with its pods, containers that cannot start or
ran out of memory, and CPU and memory against requests and limits.

**How many series that is.** Your plan limits your active series. A cluster
sends about 32 for each pod and some 165 besides: about 1,100 for 3 nodes with
30 pods, 3,400 for 3 nodes with 100. The portal's Usage page shows your own number.

**The nodes' disks and load** are not in it: the Machines integration sends
those, from an Alloy on each node. You do not need it for the Kubernetes
dashboards and alerts, which show each node's CPU and memory in use already.
It costs about 700 to 1,600 series for each node, often more than the pods on
it, so add it only if your plan has room.

### Send another metric

A dashboard of your own may read a metric of kube-state-metrics that is not
sent. To add it:

1. In `config.alloy`, find `prometheus.relabel "kubernetes_state"`.
2. At the end of its `regex`, before the closing quote, add `|` and the
   metric's name, such as `|kube_ingress_info`. A whole group goes as
   `|kube_horizontalpodautoscaler_.*`.
3. In the folder of that file, apply it:

   ```bash
   kubectl --namespace telopi create configmap telopi-alloy --from-file=config.alloy \
     --dry-run=client -o yaml | kubectl apply -f -
   kubectl --namespace telopi rollout restart deployment/alloy
   ```

Keep the changed file: running Connect's steps again writes the default one.
It arrives within a few minutes, and counts towards your active series.

## What you need

Connect > Kubernetes sets up all of this, in the namespace `telopi`, from a
machine with `kubectl` and Helm pointed at the cluster:

1. **The Helm charts** of kube-state-metrics (`prometheus-community`) and
   Alloy (`grafana`).
2. **kube-state-metrics** in the namespace `telopi`:

   ```bash
   helm upgrade --install kube-state-metrics prometheus-community/kube-state-metrics --namespace telopi \
     --set 'metricLabelsAllowlist[0]=nodes=[node.kubernetes.io/instance-type\,topology.kubernetes.io/region]'
   ```

   The setting sends each node's server type and region too
   (`kube_node_labels`); everything else works without it. If you installed it
   before without the setting, run this again. If you gave the chart settings
   of your own, add `--reset-then-reuse-values` (Helm 3.14 or later), or Helm
   drops them.
   The snippet finds it by the label
   `app.kubernetes.io/name=kube-state-metrics` and its port named `http`, as
   the chart sets them, in any namespace.
3. **Your ingest key's password in a Secret**, `telopi-alloy`, as
   `TELOPI_PASSWORD`. The step asks for the password, so it is in no command
   and not in your shell's history. The key's username is in the snippet.
4. **Alloy's configuration in a ConfigMap**, `telopi-alloy`, under the key
   `config.alloy`: the snippet, with the cluster's name as `ENVIRONMENT`, as
   you call it in Telopi.
5. **Alloy**, one replica (`controller.type=deployment`,
   `controller.replicas=1`), from Grafana's chart, reading that ConfigMap
   (`alloy.configMap.create=false`, `alloy.configMap.name=telopi-alloy`,
   `alloy.configMap.key=config.alloy`) and that Secret
   (`alloy.envFrom[0].secretRef.name=telopi-alloy`). Its service account may
   `get`, `list` and `watch` nodes, endpoints, services, pods and their logs
   (`pods/log`), which the chart's role allows, and `get` `nodes/proxy`,
   which the chart does not: a ClusterRole `telopi-alloy-kubelet` bound to
   `telopi:alloy` adds it. Alloy reads the Secret only when it starts, so
   after changing the password restart it:
   `kubectl --namespace telopi rollout restart deployment/alloy`.

Connect's last step, See it arrive, shows Arriving for logs and metrics
within a few minutes, and the Kubernetes dashboards fill.

**If Alloy already runs in your cluster**, add the snippet above to its
configuration instead, with `TELOPI_PASSWORD` in its environment and
kube-state-metrics installed as in step 2. Its service account needs the same
permissions, `nodes/proxy` included.

**One Alloy reads every pod's logs through the API server**
(`loki.source.kubernetes`), not from the nodes' disks, so it runs as a
Deployment with one replica and needs no host paths. That suits small and
medium clusters. On a large or busy one, run Alloy as a DaemonSet that reads
`/var/log/pods` on each node instead. Alloy does not keep how far it has read
when its pod is replaced: it then sends the last hour's lines again, and leaves
older ones out.

Grafana's Kubernetes monitoring Helm chart (`k8s-monitoring`) sends the same
metrics and logs, and works too: give its destination your ingest address
and key, and its `cluster.name` the environment's name.

## Alerts

| Alert | Fires when | Threshold you can change |
| --- | --- | --- |
| PodCrashLooping | A container keeps exiting and Kubernetes waits longer before each restart, for 15 minutes | |
| ImagePullBackOff | A container cannot pull its image, for 15 minutes | |
| PodNotReady | A pod stays pending, or on a node that stopped reporting | `pod_not_ready_for`, 15 minutes |
| DeploymentReplicasMismatch | A Deployment has fewer available pods than it wants, for 15 minutes | |
| StatefulSetReplicasMismatch | A StatefulSet has fewer ready pods than it wants, for 15 minutes | |
| DaemonSetNotAvailable | A DaemonSet's pod is missing on some node, for 15 minutes | |
| ContainerOOMKilled | A container was killed for using more memory than its limit | |
| JobFailed | A Job failed | |
| NodeNotReady | A node is not ready, for 15 minutes (critical) | |
| PersistentVolumeAlmostFull | A persistent volume is nearly full, for 15 minutes | `volume_percent`, 90% |
| CPUThrottlingHigh | A container's CPU limit holds it back, for 15 minutes | `throttled_percent`, 25% |

## Source and licence

Written for Telopi in this repository: the dashboards, the alert rules and
this snippet; nothing is copied from elsewhere. The metrics are those of
[kube-state-metrics](https://github.com/kubernetes/kube-state-metrics),
the kubelet and [cAdvisor](https://github.com/google/cadvisor), all
Apache-2.0.
