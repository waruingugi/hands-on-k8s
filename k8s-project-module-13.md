# Module 13 — Production Resilience *(capstone)*

> **Hands-on rule:** type every command. This is the capstone. Your app is hardened, scaled, scheduled, and secured — but a few production realities remain: surviving **node maintenance** without dropping below capacity, rolling out updates **without dropping requests**, shutting pods down **gracefully** instead of mid-request, and giving the whole app a real **front door** instead of port-forward. This module adds PodDisruptionBudgets, a tuned rolling-update strategy, graceful shutdown, and Ingress — then steps back to see the complete production-shaped system you've built across thirteen modules.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: everything — `webapp` (HPA-managed, hardened, probed, resourced), `redis`, `postgres` StatefulSet, ConfigMap, Secret, RBAC.
>
> **New this module:** PodDisruptionBudget, `maxUnavailable`/`maxSurge` rolling strategy, `terminationGracePeriodSeconds`, `preStop` hooks, the shutdown sequence, Ingress + ingress controller, and a full course retrospective.

---

## Chunk 1 — Two kinds of disruption

Pods die for two categorically different reasons, and only one is something you can budget for:

- **Involuntary disruption** — a node crashes, hardware fails, the kernel OOM-kills. Unpredictable; you defend against it with *replicas* and *anti-affinity* (Modules 2, 10).
- **Voluntary disruption** — *you* (or an operator) deliberately evict pods: draining a node for an upgrade (Module 10's `drain`), a cluster autoscaler removing a node, a `kubectl delete`. Predictable and *schedulable* — which means Kubernetes can be told "don't take too many at once."

A **PodDisruptionBudget (PDB)** governs *voluntary* disruцърtion only. It tells Kubernetes: "when draining nodes, always keep at least *this many* of my pods running." Without one, a `drain` can evict *all* your app replicas at once — brief total outage during routine maintenance.

> **Mental model:** a PDB is a **minimum-staffing rule** for voluntary evictions. "You may send workers home for maintenance, but never leave the shop with fewer than N on the floor." It doesn't stop crashes (involuntary) — it stops *planned* operations from taking down too much at once. `drain` respects it and evicts pods slowly enough to honor the floor.

---

## Chunk 2 — Add a PodDisruptionBudget

Your HPA keeps the app at min 2, up to 10. A PDB ensures maintenance never drops it below a safe floor. Create `pdb.yaml`:

```yaml
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: webapp-pdb
  namespace: webapp
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app: webapp
```

`minAvailable: 1` means "during voluntary evictions, always keep ≥1 webapp pod running." (You can also express it as `maxUnavailable: 1` — the inverse. Use `minAvailable` for "never fewer than N," `maxUnavailable` for "never remove more than N at once.") Apply and inspect:

```bash
kubectl apply -f pdb.yaml
kubectl get pdb
```

```
NAME         MIN AVAILABLE   MAX UNAVAILABLE   ALLOWED DISRUPTIONS   AGE
webapp-pdb   1               N/A               1                     10s
```

**`ALLOWED DISRUPTIONS: 1`** is the live number that matters — with 2 pods running and `minAvailable: 1`, Kubernetes will allow exactly 1 to be voluntarily evicted at a time. Watch it change with replica count:

```bash
kubectl scale deployment webapp --replicas=4    # temporarily override HPA to see the effect
kubectl get pdb webapp-pdb
```

```
NAME         MIN AVAILABLE   ALLOWED DISRUPTIONS   AGE
webapp-pdb   1               3                     2m
```

Now 4 running − 1 required = **3 allowed disruptions**. The PDB math is live: `ALLOWED = running − minAvailable`. See it in action against `drain` (safely — we won't complete a drain on our only node, but the *eviction check* is what matters):

```bash
kubectl drain docker-desktop --ignore-daemonsets --delete-emptydir-data --dry-run=client 2>&1 | head -5
```

The dry-run shows what `drain` *would* evict while respecting the PDB. On a real multi-node cluster, `drain` would evict webapp pods one at a time, never dropping below 1, waiting for replacements to come up elsewhere before continuing. Restore HPA control:

```bash
kubectl scale deployment webapp --replicas=2
```

> **The PDB gotcha:** set `minAvailable` too high relative to replicas and you *block* maintenance entirely. `minAvailable: 2` with only 2 replicas = `ALLOWED DISRUPTIONS: 0` — a `drain` hangs forever, unable to evict anything without violating the budget. The PDB must leave room to actually move pods. A common safe default: `minAvailable` at ~half your typical replica count, or `maxUnavailable: 1` for small deployments.

---

## Chunk 3 — Tune the rolling-update strategy

Back in Module 2 you saw rolling updates with default settings. Now tune them explicitly — this is the `RollingUpdateStrategy` line you noticed in `describe` way back and we flagged for "later." Add a `strategy` block to the Deployment spec (sibling of `selector`/`template`):

```yaml
spec:
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1            # at most 1 pod ABOVE desired count during rollout
      maxUnavailable: 0      # never drop BELOW desired count during rollout
  selector:
    matchLabels:
      app: webapp
  # ...template as before...
```

The two knobs, which together control rollout aggressiveness vs safety:
- **`maxSurge: 1`** — during a rollout, allow up to 1 *extra* pod above the desired count (spin up the new one before removing an old one).
- **`maxUnavailable: 0`** — never let the ready count drop below desired. Combined with `maxSurge: 1`, this gives **zero-downtime, always-at-full-capacity** rollouts: a new pod comes up and passes readiness *before* an old one is removed.

```bash
kubectl apply -f deployment.yaml
kubectl describe deployment webapp | grep -i "RollingUpdateStrategy"
```

```
RollingUpdateStrategy:  0 max unavailable, 1 max surge
```

Watch a rollout honor it — trigger one and observe capacity never dips:

```bash
kubectl set image deployment/webapp webapp-api=webapp-api:1.4
kubectl get pods -l app=webapp --watch
```

You'll see a *new* pod appear (surge to 3) and only after it's `1/1 Running` does an old one terminate (back to 2) — never fewer than 2 ready. `Ctrl+C` once settled.

> **The tradeoff:** `maxUnavailable: 0, maxSurge: 1` is safest (full capacity throughout) but slowest (one-at-a-time, and needs spare node capacity for the surge pod). `maxUnavailable: 25%, maxSurge: 25%` (the default) is faster but briefly runs below capacity. For a small critical app, `0/1` is the right call. For a large fleet where brief minor capacity loss is fine, the percentage defaults roll faster.

---

## Chunk 4 — Graceful shutdown: the termination sequence

When a pod is told to stop (rollout, scale-down, eviction), it shouldn't die mid-request. Kubernetes runs a **termination sequence**, and understanding it is the difference between clean shutdowns and dropped connections. The exact order:

1. Pod marked `Terminating`; **removed from Service Endpoints immediately** (stops receiving *new* traffic — the readiness/Endpoints machinery from M3/M7).
2. **`preStop` hook runs** (if defined) — your chance to drain in-flight work.
3. **`SIGTERM`** sent to the container's main process — asking it to shut down gracefully.
4. Kubernetes waits up to **`terminationGracePeriodSeconds`** (default 30s) for the process to exit.
5. If still running after the grace period, **`SIGKILL`** — forced death.

The subtle race this prevents: without care, a pod can be sent SIGTERM while the load balancer *still* has it in rotation, dropping requests. The fix is a short `preStop` sleep that lets Endpoint removal propagate before the app starts shutting down. Add graceful-shutdown fields to the container/pod:

```yaml
    spec:
      terminationGracePeriodSeconds: 30
      containers:
        - name: webapp-api
          image: webapp-api:1.4
          # ...
          lifecycle:
            preStop:
              exec:
                command: ["sh", "-c", "sleep 5"]
          # ...
```

The `preStop: sleep 5` buys 5 seconds after "stop" is issued — during which the pod is already out of Endpoints (step 1) but not yet asked to quit — so in-flight requests finish and no new ones arrive before SIGTERM. Apply and watch a graceful termination:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

Now delete a pod and time it — it won't vanish instantly; it drains:

```bash
kubectl delete pod -l app=webapp --wait=true &
kubectl get pods -l app=webapp --watch
```

```
NAME              READY   STATUS        RESTARTS   AGE
webapp-...-xxxx   1/1     Terminating   0          5m     # sits in Terminating during preStop + drain
webapp-...-yyyy   0/1     Running       0          3s     # replacement already coming up
```

`Ctrl+C`. The `Terminating` state persists for the preStop sleep plus however long the app takes to exit cleanly — that pause *is* graceful shutdown working.

> **Why this matters:** for a real app handling requests, skipping graceful shutdown means every rollout and scale-down drops some in-flight connections — users see occasional errors during deploys. The `preStop` sleep + SIGTERM handling + adequate grace period is how production deploys stay invisible to users. It ties directly to readiness (M7): removal from Endpoints is step 1, and that only works because readiness gating is in place.

---

## Chunk 5 — Ingress: the real front door

All course long you've reached the app via `port-forward` — a dev tunnel. Production traffic comes through an **Ingress**: an HTTP(S) router that maps hostnames and paths to Services, giving you one external entry point, TLS termination, and name-based routing. An Ingress needs an **ingress controller** (the thing that actually implements the routing — nginx-ingress, Traefik, etc.); the Ingress *object* is just rules the controller reads.

Install the nginx ingress controller (Docker Desktop supports it, exposed on localhost):

```bash
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/cloud/deploy.yaml
kubectl wait --namespace ingress-nginx \
  --for=condition=ready pod \
  --selector=app.kubernetes.io/component=controller \
  --timeout=120s
```

Now the Ingress object routing a hostname to the `webapp` Service. Create `ingress.yaml`:

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: webapp-ingress
  namespace: webapp
  annotations:
    nginx.ingress.kubernetes.io/rewrite-target: /
spec:
  ingressClassName: nginx
  rules:
    - host: webapp.local
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: webapp
                port:
                  number: 80
```

Read it: "requests for host `webapp.local`, path `/`, route to the `webapp` Service on port 80." Apply:

```bash
kubectl apply -f ingress.yaml
kubectl get ingress
```

```
NAME             CLASS   HOSTS          ADDRESS     PORTS   AGE
webapp-ingress   nginx   webapp.local   localhost   80      20s
```

`ADDRESS: localhost` — the controller is reachable on your Mac. Because we used a fake hostname, send the `Host` header explicitly to test (no `/etc/hosts` edit needed):

```bash
curl -s -H "Host: webapp.local" http://localhost/ ; echo
```

```
{"message":"webapp-api is alive","pod":"webapp-...","version":"1.4"}
```

**The app, reached through a real HTTP router — no port-forward.** The request flowed: `curl → ingress-nginx controller (localhost:80) → webapp Service → a pod`. That's the production traffic path. Hit it a few times and watch the `pod` field rotate (the Service still load-balances behind the Ingress).

> **Ingress vs the Services from Module 3:** a `ClusterIP` Service is internal; `NodePort` exposes a raw port; `LoadBalancer` gives one external IP per service. **Ingress** sits above them — one entry point routing *many* hostnames/paths to *many* Services, with TLS and HTTP smarts. It's why production clusters expose a single Ingress rather than a NodePort per app. The Service still exists and still load-balances; Ingress just puts an HTTP router in front of it.

---

## Chunk 6 — The complete system

Step back and see everything you've assembled. One command to view the whole app:

```bash
kubectl get deploy,statefulset,svc,ingress,hpa,pdb,cm,secret,sa,netpol
```

```
NAME                     READY   UP-TO-DATE   AVAILABLE
deployment.apps/webapp   2/2     2            2
deployment.apps/redis    1/1     1            1

NAME                        READY
statefulset.apps/postgres   1/1

NAME               TYPE        CLUSTER-IP     PORT(S)
service/webapp     ClusterIP   10.104.12.55   80/TCP
service/redis      ClusterIP   10.104.30.11   6379/TCP
service/postgres   ClusterIP   None           5432/TCP     # headless

NAME                       CLASS   HOSTS          ADDRESS     PORTS
webapp-ingress             nginx   webapp.local   localhost   80

NAME                                        REFERENCE           TARGETS       MINPODS   MAXPODS   REPLICAS
horizontalpodautoscaler.../webapp           Deployment/webapp   cpu: 2%/50%   2         10        2

NAME                          MIN AVAILABLE   ALLOWED DISRUPTIONS
poddisruptionbudget.../webapp-pdb   1         1

NAME                          DATA
configmap/webapp-config       ...
secret/webapp-secret          Opaque
serviceaccount/webapp-sa      ...
```

**Trace what each piece does, module by module** — this is your course, made concrete in one screen:

| Piece | Module | What it gives the app |
|---|---|---|
| Deployment + ReplicaSet | 2 | self-healing, versioned rollouts |
| Service (ClusterIP) | 3 | stable address + load balancing |
| ConfigMap + Secret | 4 | config/secrets outside the image |
| redis + postgres + DNS wiring | 5 | multi-component, service discovery |
| StatefulSet + PVC | 6 | database data that survives pods |
| Probes | 7 | self-healing + traffic gating |
| requests/limits + QoS | 8 | fair scheduling, OOM protection |
| HPA | 9 | automatic scaling on load |
| anti-affinity | 10 | replicas spread across nodes |
| securityContext + RBAC | 11 | hardened container, least-privilege identity |
| NetworkPolicy | 12 | (portable) pod-to-pod firewall rules |
| PDB + rolling strategy + graceful shutdown + Ingress | 13 | survives maintenance, zero-downtime deploys, real front door |

That's a production-shaped application: it heals itself, scales to demand, survives node failure and maintenance, keeps its data, runs locked-down, and serves traffic through a real router — all declared in version-controllable YAML.

---

## Chunk 7 — Command cheat sheet

| Goal | Command |
|---|---|
| Create/inspect a PDB | `kubectl apply -f pdb.yaml` / `kubectl get pdb` |
| See allowed disruptions | `kubectl get pdb <n>` → ALLOWED DISRUPTIONS |
| Tune rollout | `spec.strategy.rollingUpdate: {maxSurge, maxUnavailable}` |
| Verify rollout strategy | `kubectl describe deployment <n>` → RollingUpdateStrategy |
| Graceful shutdown fields | `terminationGracePeriodSeconds`, `lifecycle.preStop` |
| Install ingress controller | `kubectl apply -f <ingress-nginx deploy.yaml>` |
| Create an Ingress | `kubectl apply -f ingress.yaml` |
| List ingresses | `kubectl get ingress` |
| Test via Host header | `curl -H "Host: webapp.local" http://localhost/` |
| See the whole app | `kubectl get deploy,statefulset,svc,ingress,hpa,pdb,cm,secret,sa,netpol` |

**Disruption:** PDB governs *voluntary* only; `ALLOWED = running − minAvailable`; too-high `minAvailable` blocks drains. **Rollout:** `maxUnavailable:0 + maxSurge:1` = zero-downtime. **Shutdown:** Endpoints removed → preStop → SIGTERM → grace period → SIGKILL. **Ingress:** one HTTP router in front of many Services.

---

## Chunk 8 — Final checkpoint challenges

Do these from memory — no scrolling up. This is the capstone review.

**Challenge A — surviving maintenance**
1. Distinguish voluntary from involuntary disruption, and state which a PDB governs.
2. Create a PDB keeping ≥1 webapp pod available. With 4 pods running, how many disruptions does it allow, and what's the formula? What happens if you set `minAvailable` equal to the replica count?
3. Tune the Deployment for zero-downtime rollouts. Give the two field values and explain why that combination never drops below capacity.

**Challenge B — clean shutdown & the front door**
1. List the five steps of the pod termination sequence in order. Which step stops *new* traffic, and which signal does the app receive to shut down gracefully?
2. Explain what a `preStop: sleep 5` prevents, and how it relates to readiness/Endpoints from Module 7.
3. Install an ingress controller, create an Ingress routing `webapp.local` to the app, and reach the app through it without port-forward. Explain the request path and how Ingress differs from a NodePort Service.

**Challenge C — the whole system**
1. In one command, list every object making up the app. For any five, name the module it came from and the single capability it provides.
2. Pick three failure modes the app now survives (node crash, node maintenance, dependency outage, bad rollout, compromised pod) and name the specific mechanism that handles each.
3. The app is reached at `webapp.local`, scales 2–10 on CPU, keeps ≥1 pod during drains, and never drops a request on deploy. Name the four Module-13 objects/settings responsible, one per property.

**Bonus question (capstone synthesis):** A node running 1 of your 2 app pods needs an OS upgrade. Walk through *everything* that happens when an operator runs `kubectl drain` on it — naming the roles of the **PDB**, **anti-affinity**, **readiness probe**, **preStop hook**, **rolling capacity**, and **Service Endpoints** — such that the upgrade completes with zero dropped user requests and the app never drops below one running pod. This is the whole course in one answer.

---

## Course complete

You started at a single bare pod that died when deleted, and finished at a self-healing, auto-scaling, node-failure-tolerant, data-persistent, security-hardened, gracefully-deploying application served through a real HTTP router — every piece declared in YAML you could commit to git and reproduce on any cluster.

**Where this goes next**, if you want to keep building:
- **Helm** — package this entire manifest set into one installable, versioned chart (you have a Helm course already; this app is the perfect thing to templatize).
- **Argo CD / GitOps** — have the cluster pull its desired state from git automatically, so `git push` *is* your deploy.
- **Prometheus + Grafana** — real metrics and dashboards for the app you just built, beyond `kubectl top`.
- **A real multi-node cluster** (kind, k3s, or cloud) — to finally *watch* anti-affinity spread pods and NetworkPolicies actually enforce, the two things Docker Desktop could only simulate.

Every manifest you wrote is portable. Point `kubectl` at a real cluster and the same files build the same system.

*End of Module 13 — and end of the course.*
