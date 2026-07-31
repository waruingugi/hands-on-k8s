# Module 9 — Scaling: Manual → Automatic

> **Hands-on rule:** type every command. Module 8's requests weren't busywork — they're the *fuel* for autoscaling. The **HorizontalPodAutoscaler (HPA)** watches how much CPU your pods actually use *as a percentage of their requests* and adds or removes replicas to keep that percentage near a target you choose. This module scales the app by hand first (to feel the manual baseline), installs the metrics pipeline the HPA needs, then wires up a real HPA and drives live traffic at it to watch pods appear under load and disappear when it subsides.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: `webapp` (3/3) with **requests set** (Module 8), `redis`, `postgres` StatefulSet, metrics-server working (`kubectl top pods` returns numbers). Check: `kubectl top pods`.
>
> **Reaching the app:** `kubectl port-forward` as always.
>
> **New this module:** manual `scale`, the HPA object, target utilization, `metrics-server` (confirm/install), load generation, scale-up/scale-down behavior, and stabilization windows.

---

## Chunk 1 — Two kinds of scaling, and which one we mean

There are two axes of scaling, and conflating them causes confusion:

- **Horizontal scaling** — *more pods.* Add replicas to share load. This is the Kubernetes-native way, and what the HPA does. Stateless web apps like `webapp-api` scale horizontally beautifully — every replica is identical and the Service load-balances across them (Module 3).
- **Vertical scaling** — *bigger pods.* Give one pod more CPU/memory (raise its requests/limits). There's a VerticalPodAutoscaler for this, but it's less common and disruptive (it restarts pods to resize them).

> **Mental model:** horizontal scaling is hiring more workers; vertical scaling is giving one worker a bigger desk. For a stateless API under variable traffic, hiring more workers (horizontal) is almost always the right move — which is why the HPA is the workhorse. Databases (stateful, hard to replicate) are the classic thing you *don't* horizontally autoscale, which is why our Postgres StatefulSet stays at 1.

This module is entirely about **horizontal** scaling of the stateless app.

---

## Chunk 2 — Manual scaling: the baseline

You've met `kubectl scale` in passing (Module 2). Use it deliberately now to establish the manual baseline the HPA will later automate. Scale up:

```bash
kubectl scale deployment webapp --replicas=5
kubectl get pods -l app=webapp
```

```
NAME                       READY   STATUS    RESTARTS   AGE
webapp-...-aaaa            1/1     Running   0          10m
webapp-...-bbbb            1/1     Running   0          10m
webapp-...-cccc            1/1     Running   0          10m
webapp-...-dddd            0/1     Running   0          4s
webapp-...-eeee            0/1     Running   0          4s
```

Two new pods spinning up. Watch them become ready and enter the Service's Endpoints (the M3+M7 machinery):

```bash
kubectl get endpoints webapp
```

```
NAME     ENDPOINTS                                                          AGE
webapp   10.1.0.41:5000,10.1.0.42:5000,10.1.0.43:5000,10.1.0.44:5000 + 1   6h
```

Five endpoints once all are ready. Scale back to 3:

```bash
kubectl scale deployment webapp --replicas=3
```

**The problem with manual scaling:** *you* have to know when load is rising, be awake to react, and guess the right number. Traffic spikes at 3am; nobody scales; the app falls over. Manual scaling is fine for planned changes, useless for reacting to real demand. That's the gap the HPA fills — automatic, metric-driven scaling with no human in the loop.

---

## Chunk 3 — Confirm the metrics pipeline

The HPA can't act without knowing current CPU usage, and that comes from **metrics-server** (installed in Module 8). Confirm it's alive — this is a hard prerequisite:

```bash
kubectl top pods -l app=webapp
```

```
NAME              CPU(cores)   MEMORY(bytes)
webapp-...-aaaa   2m           38Mi
webapp-...-bbbb   1m           37Mi
webapp-...-cccc   2m           39Mi
```

If you get numbers, you're good. If you get `error: Metrics API not available`, metrics-server isn't ready — (re)install and patch it for Docker Desktop's self-signed kubelet cert:

```bash
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
kubectl rollout status deployment metrics-server -n kube-system
```

Wait ~30s and re-run `kubectl top pods` until numbers appear. **The HPA reads exactly these numbers** — it computes each pod's CPU usage as a fraction of its *request* (the 100m from Module 8), averages across pods, and compares to your target. No metrics-server, no HPA. That's why Module 8 had to come first.

---

## Chunk 4 — Create the HPA

Create the autoscaler. The imperative form is genuinely the common way for HPAs, so we'll use it then capture it as YAML. This says "keep average CPU at 50% of requests, between 2 and 10 replicas":

```bash
kubectl autoscale deployment webapp --cpu-percent=50 --min=2 --max=10
```

```
horizontalpodautoscaler.autoscaler/webapp autoscaled
```

Look at it:

```bash
kubectl get hpa
```

```
NAME     REFERENCE           TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
webapp   Deployment/webapp   cpu: 2%/50%   2         10        3          20s
```

Read `TARGETS: cpu: 2%/50%` — **current** average CPU utilization is 2%, **target** is 50%. Since 2% is far below 50%, the HPA will scale *down* toward its minimum (2). Wait a minute and check:

```bash
kubectl get hpa webapp
kubectl get pods -l app=webapp
```

```
NAME     REFERENCE           TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
webapp   Deployment/webapp   cpu: 2%/50%   2         10        2          2m
```

It scaled to 2 — the minimum — because there's no load to justify more. Now capture the HPA as a durable manifest (declarative discipline). Save `hpa.yaml`:

```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: webapp
  namespace: webapp
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: webapp
  minReplicas: 2
  maxReplicas: 10
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 50
```

```bash
kubectl apply -f hpa.yaml     # idempotent — matches what autoscale created
```

The `autoscaling/v2` API and the `metrics:` list are the modern form — it supports memory and custom metrics too, not just CPU. `scaleTargetRef` points at the Deployment to scale; the rest mirrors the imperative flags.

> **The HPA-vs-replicas tension (callback to Module 2):** your `deployment.yaml` still says `replicas: 3`. **Once an HPA owns a Deployment, the HPA controls the replica count** — but if you `kubectl apply -f deployment.yaml`, you'll briefly fight the HPA (the apply sets 3, the HPA corrects back). Best practice: **remove the `replicas:` field from `deployment.yaml` entirely** once an HPA manages it, so the two never conflict. Do that now — delete the `replicas: 3` line from `deployment.yaml`.

---

## Chunk 5 — Drive load and watch it scale UP

Time for the payoff. We'll generate real CPU load against the app and watch the HPA add pods. Open **two terminals**.

**Terminal 1 — watch the HPA and pods live:**

```bash
kubectl get hpa webapp --watch
```

**Terminal 2 — generate load.** Run a throwaway pod that hammers the app's Service with a busy loop of requests. The app's `/` route does a little work per request; enough concurrent hits will push CPU up:

```bash
kubectl run load-gen --rm -it --image=busybox --restart=Never -- \
  sh -c "while true; do wget -q -O- http://webapp/ >/dev/null; done"
```

This runs an infinite request loop from inside the cluster, hitting the `webapp` Service (DNS from M3). Leave it running and watch Terminal 1 over the next 1–2 minutes:

```
NAME     REFERENCE           TARGETS         MINPODS   MAXPODS   REPLICAS   AGE
webapp   Deployment/webapp   cpu: 2%/50%     2         10        2          5m
webapp   Deployment/webapp   cpu: 145%/50%   2         10        2          6m    # load hits
webapp   Deployment/webapp   cpu: 145%/50%   2         10        4          6m    # HPA reacts
webapp   Deployment/webapp   cpu: 90%/50%    2         10        4          7m
webapp   Deployment/webapp   cpu: 78%/50%    2         10        6          7m    # more pods
webapp   Deployment/webapp   cpu: 48%/50%    2         10        6          8m    # settling near target
```

**Watch the story unfold:** CPU shoots to 145% of requests → the HPA computes it needs more pods to bring the *average* back toward 50% → replicas climb (2 → 4 → 6) → as pods are added, per-pod CPU drops → it settles near the 50% target. That's a closed feedback loop doing exactly what a human would, automatically. The scaling math, roughly: `desiredReplicas = ceil(currentReplicas × currentUtilization / targetUtilization)`. At 145% with 2 pods and a 50% target: `ceil(2 × 145/50) = ceil(5.8) = 6` (approached in steps).

Confirm the new pods are real and serving:

```bash
kubectl get pods -l app=webapp        # (in a third terminal, or after)
```

```
NAME                       READY   STATUS    RESTARTS   AGE
webapp-...-aaaa            1/1     Running   0          10m
webapp-...-bbbb            1/1     Running   0          10m
webapp-...-...             1/1     Running   0          90s
webapp-...-...             1/1     Running   0          90s
webapp-...-...             1/1     Running   0          40s
webapp-...-...             1/1     Running   0          40s
```

---

## Chunk 6 — Stop load and watch it scale DOWN

In **Terminal 2**, stop the load generator with `Ctrl+C` (the `--rm` deletes the pod automatically). Now watch Terminal 1 — but note the timing, because it teaches an important safety behavior:

```
NAME     REFERENCE           TARGETS       MINPODS   MAXPODS   REPLICAS   AGE
webapp   Deployment/webapp   cpu: 5%/50%   2         10        6          9m     # load gone, still 6!
webapp   Deployment/webapp   cpu: 3%/50%   2         10        6          12m    # ...still 6...
webapp   Deployment/webapp   cpu: 2%/50%   2         10        4          14m    # finally scaling down
webapp   Deployment/webapp   cpu: 2%/50%   2         10        2          15m    # back to minimum
```

**Scale-down is deliberately slow.** The moment load dropped, CPU fell to 5% — but the HPA *did not* immediately drop pods. It waited (by default a **5-minute stabilization window**) before scaling down. **Predict the reason** before reading on.

The reason: **scaling down aggressively is dangerous.** If traffic is spiky — bursts with brief lulls — and the HPA scaled down instantly during each lull, it'd thrash: remove pods, get slammed again, scramble to add them back, over and over ("flapping"). The stabilization window says "stay scaled up for a while after load drops, in case it comes back." Scale-*up* is fast (react to pain immediately); scale-*down* is slow (don't over-correct). That asymmetry is intentional and correct.

You can see and tune the behavior:

```bash
kubectl describe hpa webapp | grep -A8 "Behavior\|Events"
```

The `Events` section narrates every scaling decision the HPA made — a useful audit trail:

```
Events:
  Type    Reason             Age    From                       Message
  Normal  SuccessfulRescale  8m     horizontal-pod-autoscaler  New size: 4; reason: cpu resource utilization above target
  Normal  SuccessfulRescale  6m     horizontal-pod-autoscaler  New size: 6; reason: cpu resource utilization above target
  Normal  SuccessfulRescale  1m     horizontal-pod-autoscaler  New size: 2; reason: All metrics below target
```

Each line: what it did, when, and *why*. When someone asks "why did we suddenly have 6 pods at 2am?", this is the answer.

---

## Chunk 7 — Tuning scale-down behavior (optional depth)

The default 5-minute scale-down window is conservative. You can tune it via the `behavior` field — useful to know exists. Example that makes scale-down quicker but still controlled:

```yaml
spec:
  # ...scaleTargetRef, min/max, metrics as before...
  behavior:
    scaleDown:
      stabilizationWindowSeconds: 60      # wait only 60s after load drops
      policies:
        - type: Percent
          value: 50                        # remove at most 50% of pods per step
          periodSeconds: 60
    scaleUp:
      stabilizationWindowSeconds: 0        # scale up immediately
      policies:
        - type: Pods
          value: 4                         # add up to 4 pods per step
          periodSeconds: 30
```

The `policies` cap *how fast* each direction moves — "at most 50% fewer pods per minute" prevents a cliff, "up to 4 pods per 30s" bounds a stampede. You rarely need this until you have real traffic patterns to tune against, but knowing the knob exists means you're not stuck with defaults when flapping becomes a real problem.

---

## Chunk 8 — Manufactured failure: the HPA that can't read metrics

The most common HPA failure: it shows `<unknown>` for the current metric and never scales. The usual cause is missing requests or a dead metrics-server. Simulate the "no requests" version — the subtler one. Create a second deployment *without* CPU requests and try to autoscale it:

```bash
kubectl create deployment norequest --image=nginx:1.27-alpine
kubectl autoscale deployment norequest --cpu-percent=50 --min=1 --max=5
kubectl get hpa norequest
```

```
NAME        REFERENCE              TARGETS              MINPODS   MAXPODS   REPLICAS   AGE
norequest   Deployment/norequest   cpu: <unknown>/50%   1         5         1          30s
```

**`TARGETS: cpu: <unknown>/50%`** — the smoking gun. The HPA targets a *percentage of CPU requests*, but this deployment set **no CPU request**, so there's no denominator to compute a percentage against. The HPA is stuck; it can never scale. Diagnose:

```bash
kubectl describe hpa norequest | grep -A3 Conditions
```

```
Conditions:
  Type           Status  Reason                   Message
  ScalingActive  False   FailedGetResourceMetric  the HPA was unable to compute the replica count:
                                                   failed to get cpu utilization: missing request for cpu
```

`missing request for cpu` — stated plainly. **The rule:** a CPU-utilization HPA *requires* a CPU request on the target's containers. This is the deepest reason Module 8 came before Module 9 — the HPA is literally built on top of requests. Clean up:

```bash
kubectl delete hpa norequest
kubectl delete deployment norequest
```

> The other flavor of this failure is `cpu: <unknown>` across *all* HPAs at once — that's metrics-server being down, not a missing request. One HPA unknown → check that deployment's requests; *all* HPAs unknown → check metrics-server (`kubectl top pods` will also fail).

---

## Chunk 9 — Clean end state

Leave the HPA managing the app (Module 10 keeps it). Confirm:

```bash
kubectl get hpa,deploy -l app=webapp
kubectl get hpa webapp
```

```
NAME                                         REFERENCE           TARGETS       MINPODS   MAXPODS   REPLICAS
horizontalpodautoscaler.../webapp            Deployment/webapp   cpu: 2%/50%   2         10        2

NAME                     READY   UP-TO-DATE   AVAILABLE
deployment.apps/webapp   2/2     2            2
```

An HPA holding the app at its minimum (2) under no load, ready to scale to 10 under pressure — and with `replicas:` removed from `deployment.yaml` so nothing fights it. That's production-grade elasticity.

---

## Chunk 10 — Command cheat sheet

| Goal | Command |
|---|---|
| Scale manually | `kubectl scale deployment <n> --replicas=<N>` |
| Confirm metrics pipeline | `kubectl top pods` |
| Create an HPA (imperative) | `kubectl autoscale deployment <n> --cpu-percent=50 --min=2 --max=10` |
| List HPAs (current/target) | `kubectl get hpa` |
| HPA detail + scaling events | `kubectl describe hpa <n>` |
| Watch scaling live | `kubectl get hpa <n> --watch` |
| Generate in-cluster load | `kubectl run load-gen --rm -it --image=busybox --restart=Never -- sh -c "while true; do wget -q -O- http://<svc>/ >/dev/null; done"` |
| Diagnose `<unknown>` metric | `kubectl describe hpa <n>` → Conditions |

**Key facts:** HPA scales on `usage / request`, so **requests are mandatory**. Scale-up fast, scale-down slow (default ~5-min stabilization). `<unknown>` on one HPA = missing request; on all = metrics-server down.

---

## Chunk 11 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — manual vs automatic**
1. Scale the app to 5 by hand, confirm 5 endpoints, then back to 3. State in one sentence why manual scaling is insufficient for real traffic.
2. Distinguish horizontal from vertical scaling, and say which the HPA does and why it suits a stateless API.

**Challenge B — the autoscaler in action**
1. Create an HPA targeting 50% CPU, min 2, max 10, and capture it as YAML. Name the field that points it at the Deployment.
2. Drive load with an in-cluster generator and describe, in order, what happens to CPU% and replica count. Roughly compute the target replicas at 150% CPU with 2 pods and a 50% target.
3. Stop the load. Does it scale down immediately? Explain the stabilization window and *why* scale-down is deliberately slower than scale-up.

**Challenge C — the broken HPA**
1. Create a deployment with no CPU request and an HPA on it. What does `TARGETS` show, and what does `describe hpa` → Conditions say?
2. State the rule this proves about HPAs and requests, and why it explains Module 8's ordering.
3. Distinguish the two causes of a `<unknown>` metric: one HPA vs all HPAs.

**Bonus question (mental model):** You set `replicas: 3` in `deployment.yaml`, create an HPA with min=2/max=10, then run `kubectl apply -f deployment.yaml` while the app is under no load. Describe the brief tug-of-war that follows, who wins and why, and the one-line change to `deployment.yaml` that prevents the conflict permanently. Then explain why the HPA reads *requests* rather than *limits* when computing utilization.

---

*End of Module 9. Next: Module 10 — Scheduling Control *(deep-dive spike)*, where we take command of *where* pods land — node affinity, pod affinity/anti-affinity, and taints/tolerations — and confront the honest limitation of a single-node Docker Desktop cluster, bringing in `kind` for a multi-node demo so anti-affinity actually has somewhere to spread.*
