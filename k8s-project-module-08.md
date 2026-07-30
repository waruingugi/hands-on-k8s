# Module 8 — Resource Management & QoS *(deep-dive spike)*

> **Hands-on rule:** type every command. This is the first **deep-dive** module — a topic your last course skimmed, done properly here. So far every pod has run with *no* resource constraints, competing freely for the node's CPU and memory. That's a time bomb: one leaky pod can starve everything else, and Kubernetes has no basis for smart scheduling or eviction decisions. This module sets **requests** and **limits**, explains the three **Quality-of-Service classes** they produce, triggers a real **OOMKill**, and shows *why the pod Kubernetes evicts under pressure is a consequence of choices you made in your manifest*.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: `webapp` (3/3), `redis` (1/1), `postgres` StatefulSet (1/1), all probed from Module 7. Check: `kubectl get deploy,statefulset`.
>
> **New this module:** `requests` vs `limits`, CPU vs memory semantics (throttle vs kill), the three QoS classes (Guaranteed / Burstable / BestEffort), OOMKilled, eviction order, and `LimitRange`/`ResourceQuota` for namespace-wide guardrails.

---

## Chunk 1 — Requests and limits: the two numbers that change everything

Every container can declare two numbers per resource (CPU and memory):

- **`request`** — the amount the container is *guaranteed*. The **scheduler** uses requests to decide which node a pod fits on: it only places a pod where the sum of requests still fits the node's capacity. Requests are about **scheduling and guarantees**.
- **`limit`** — the *ceiling* the container may not exceed. The **kubelet/kernel** enforces limits at runtime. Limits are about **capping**.

The two resources behave *fundamentally differently* when a container pushes past its limit, and this is the single most important fact in the module:

> **CPU is compressible; memory is not.**
> - Exceed your **CPU limit** → the container is **throttled** (slowed down). Nothing dies. It just runs less often.
> - Exceed your **memory limit** → the container is **killed** — `OOMKilled` — because you can't "slow down" memory; the kernel's only lever is to kill the process.

Burn that in: **too much CPU = throttled (survivable); too much memory = OOMKilled (fatal).** Nearly every resource incident traces back to this asymmetry.

Units:
- **CPU** in *cores* or *millicores*: `1` = one full core, `500m` = half a core, `250m` = a quarter.
- **Memory** in bytes with suffixes: `Mi` (mebibytes), `Gi` (gibibytes). `128Mi`, `256Mi`, `1Gi`.

---

## Chunk 2 — Add requests and limits to the app

Give the `webapp-api` container modest requests and limits. Full container spec (probes elided for brevity — keep the Module 7 probes in place):

```yaml
      containers:
        - name: webapp-api
          image: webapp-api:1.3
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          envFrom:
            - configMapRef:
                name: webapp-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
          resources:
            requests:
              cpu: "100m"
              memory: "64Mi"
            limits:
              cpu: "250m"
              memory: "128Mi"
          # ... startupProbe / livenessProbe / readinessProbe from Module 7 ...
```

This says: *guarantee me 100 millicores and 64Mi; never let me exceed 250 millicores or 128Mi.* Apply and read it back:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl describe pod -l app=webapp | grep -A6 -i limits
```

```
    Limits:
      cpu:     250m
      memory:  128Mi
    Requests:
      cpu:     100m
      memory:  64Mi
```

The container now has a guaranteed floor and a hard ceiling. See live usage against those numbers:

```bash
kubectl top pods -l app=webapp
```

```
NAME              CPU(cores)   MEMORY(bytes)
webapp-...-aaaa   2m           38Mi
webapp-...-bbbb   1m           37Mi
webapp-...-cccc   2m           39Mi
```

(`kubectl top` needs metrics-server. On Docker Desktop it's usually present; if you get `Metrics API not available`, we install it in Module 9 for the autoscaler — for now, `describe` shows the configured values regardless.)

Each pod uses ~38Mi against a 64Mi request and 128Mi limit — comfortable headroom. Let's remove that headroom on purpose.

---

## Chunk 3 — Trigger a real OOMKill

Nothing teaches memory limits like watching one enforced. We'll run a throwaway pod that deliberately allocates more memory than its limit and watch the kernel kill it.

Create `oom-test.yaml` — a pod with a tiny 64Mi limit running a command that tries to grab 200Mi:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: oom-test
  namespace: webapp
spec:
  restartPolicy: Never
  containers:
    - name: hog
      image: python:3.12-alpine
      command:
        - python
        - -c
        - |
          print("allocating...", flush=True)
          x = bytearray(200 * 1024 * 1024)   # try to grab 200Mi
          print("got it", flush=True)
      resources:
        requests:
          memory: "32Mi"
        limits:
          memory: "64Mi"
```

**Predict:** does it print `got it`, or die first?

```bash
kubectl apply -f oom-test.yaml
kubectl get pod oom-test --watch
```

```
NAME       READY   STATUS      RESTARTS   AGE
oom-test   0/1     Pending     0          0s
oom-test   0/1     ContainerCreating   0  1s
oom-test   0/1     OOMKilled   0          4s
```

`Ctrl+C`. **`OOMKilled`** — it never printed `got it`. The moment its allocation crossed 64Mi, the kernel's OOM killer terminated it. Read the evidence in `describe`:

```bash
kubectl describe pod oom-test | grep -A5 "Last State"
```

```
    Last State:     Terminated
      Reason:       OOMKilled
      Exit Code:    137
      ...
```

**`Reason: OOMKilled`, `Exit Code: 137`.** Memorize `137` — it's `128 + 9` (SIGKILL), the universal signature of a container killed for exceeding memory. When you see exit 137 in the wild, think "memory limit" immediately. Clean up:

```bash
kubectl delete pod oom-test
```

> **The lesson:** the limit did exactly its job — it contained a memory-hungry process instead of letting it consume the whole node and take neighbors down with it. A memory limit is a blast-radius fence. But set it *too* low and you OOMKill a healthy app (the memory analog of Module 7's too-aggressive liveness probe). Right-sizing is the craft.

---

## Chunk 4 — The three QoS classes

Here's where the choices in your manifest become fate. Based on *how* you set requests and limits, Kubernetes assigns each pod a **Quality of Service class**, and that class decides **who gets killed first when the node runs out of memory.**

The three classes, from most to least protected:

| QoS Class | How you get it | Eviction priority |
|---|---|---|
| **Guaranteed** | requests **==** limits, for *both* CPU and memory, on every container | Killed **last** |
| **Burstable** | at least one request set, but not equal to limits (or only some set) | Killed **middle** |
| **BestEffort** | **no** requests or limits at all | Killed **first** |

> **Mental model:** QoS is a lifeboat priority. When the node is sinking (out of memory), Kubernetes evicts pods to survive — and it throws the **BestEffort** pods overboard first (they made no promises, so they're cheapest to sacrifice), **Burstable** next, and protects **Guaranteed** pods longest (they asked for exactly what they use, so they're the best citizens). **Your resource settings *are* your survival ranking.**

Check what class your pods landed in. The app has requests ≠ limits, so it should be Burstable:

```bash
kubectl get pod -l app=webapp -o jsonpath='{.items[0].status.qosClass}{"\n"}'
```

```
Burstable
```

Now *make* a Guaranteed pod and a BestEffort pod to see all three. Create `qos-demo.yaml` (two pods in one file):

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: qos-guaranteed
  namespace: webapp
spec:
  containers:
    - name: app
      image: nginx:1.27-alpine
      resources:
        requests:
          cpu: "100m"
          memory: "64Mi"
        limits:
          cpu: "100m"          # equal to request
          memory: "64Mi"       # equal to request
---
apiVersion: v1
kind: Pod
metadata:
  name: qos-besteffort
  namespace: webapp
spec:
  containers:
    - name: app
      image: nginx:1.27-alpine
      # no resources block at all
```

```bash
kubectl apply -f qos-demo.yaml
kubectl get pods qos-guaranteed qos-besteffort webapp-... \
  -o custom-columns=NAME:.metadata.name,QOS:.status.qosClass
```

```
NAME             QOS
qos-guaranteed   Guaranteed
qos-besteffort   BestEffort
```

**Guaranteed** because requests equal limits on every resource; **BestEffort** because nothing was set. Confirm the rule directly:

```bash
kubectl describe pod qos-guaranteed | grep "QoS Class"
kubectl describe pod qos-besteffort | grep "QoS Class"
```

```
QoS Class:  Guaranteed
QoS Class:  BestEffort
```

Clean up the demos:

```bash
kubectl delete -f qos-demo.yaml
```

> **The practical rule:** for anything you care about surviving pressure — your database, critical services — aim for **Guaranteed** (requests == limits). For flexible workloads that can tolerate a restart, **Burstable** is fine and more efficient (you can burst above request when the node has room). **BestEffort is for the truly disposable** — it's first out the airlock. Most production app pods land Burstable by design; databases often go Guaranteed.

---

## Chunk 5 — Give Postgres Guaranteed QoS

Practice the principle on the component that most deserves protection. Your Postgres StatefulSet has no resource block yet — meaning it's currently **BestEffort**, the *first* thing evicted under memory pressure. For a database, that's exactly backwards. Fix it to Guaranteed.

Add a `resources` block to the Postgres container in `postgres-statefulset.yaml` with requests **equal** to limits:

```yaml
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "250m"
              memory: "256Mi"
```

```bash
kubectl apply -f postgres-statefulset.yaml
kubectl rollout status statefulset postgres
kubectl get pod postgres-0 -o jsonpath='{.status.qosClass}{"\n"}'
```

```
Guaranteed
```

Postgres is now Guaranteed — Kubernetes will protect it longest when the node is under pressure, evicting BestEffort and Burstable pods before touching your database. You just used QoS as a deliberate reliability tool, which is the whole point.

---

## Chunk 6 — CPU throttling vs memory killing, seen directly

Reinforce the compressible/incompressible asymmetry with a quick observation. A container over its *CPU* limit doesn't die — it's throttled. There's no dramatic status change like `OOMKilled`; instead the kernel just schedules it less. You detect CPU throttling through metrics, not pod status:

```bash
kubectl top pods -l app=webapp
```

If a pod's CPU sat pinned at its limit (e.g. `250m` against a `250m` limit) with work queuing up, that's throttling — the app runs slower but stays up. Contrast the two failure signatures you now know:

| Symptom | Resource | Pod status | What to do |
|---|---|---|---|
| Slow, but `Running`, no restarts | CPU over limit | `Running` | raise CPU limit or optimize |
| `OOMKilled`, exit `137`, RESTARTS climb | Memory over limit | `OOMKilled` | raise memory limit or fix leak |

**A memory problem announces itself (dead pod, exit 137); a CPU problem hides (a healthy-looking but sluggish pod).** That's why CPU issues are trickier to spot — nothing crashes.

---

## Chunk 7 — Namespace guardrails: LimitRange and ResourceQuota

Relying on every developer to set sane requests/limits doesn't scale. Two namespace-level objects enforce policy so mistakes can't happen.

**`LimitRange`** — sets *defaults* and *bounds* per container in a namespace. A container with no resources block inherits the defaults (so nothing lands BestEffort by accident). Create `limitrange.yaml`:

```yaml
apiVersion: v1
kind: LimitRange
metadata:
  name: webapp-limits
  namespace: webapp
spec:
  limits:
    - type: Container
      default:               # applied as limit if none specified
        cpu: "250m"
        memory: "128Mi"
      defaultRequest:        # applied as request if none specified
        cpu: "100m"
        memory: "64Mi"
      max:                   # no container may exceed these
        cpu: "1"
        memory: "512Mi"
```

```bash
kubectl apply -f limitrange.yaml
kubectl describe limitrange webapp-limits
```

Now prove defaults get injected — run a pod with *no* resources and check it's no longer BestEffort:

```bash
kubectl run defaulttest --image=nginx:1.27-alpine
kubectl get pod defaulttest -o jsonpath='{.status.qosClass}{"\n"}'
```

```
Burstable
```

**Burstable, not BestEffort** — the LimitRange injected the default request/limit even though the pod declared none. The namespace now has a safety floor. Clean up:

```bash
kubectl delete pod defaulttest
```

**`ResourceQuota`** — caps the *total* resources a namespace may consume, so one team/namespace can't hog the cluster. Create `resourcequota.yaml`:

```yaml
apiVersion: v1
kind: ResourceQuota
metadata:
  name: webapp-quota
  namespace: webapp
spec:
  hard:
    requests.cpu: "2"
    requests.memory: "2Gi"
    limits.cpu: "4"
    limits.memory: "4Gi"
    pods: "20"
```

```bash
kubectl apply -f resourcequota.yaml
kubectl describe resourcequota webapp-quota
```

```
Name:            webapp-quota
Resource         Used   Hard
--------         ----   ----
limits.cpu       1250m  4
limits.memory    896Mi  4Gi
pods             5      20
requests.cpu     650m   2
requests.memory  512Mi  2Gi
```

The `Used` column shows your current consumption against the caps. **Once a ResourceQuota exists, every pod in the namespace *must* declare requests/limits** (or a LimitRange must supply defaults) — otherwise creation is rejected. That's a deliberate forcing function: quota makes resource-setting mandatory, LimitRange makes it painless.

> **How they combine in practice:** `ResourceQuota` caps the namespace total (the ceiling for the whole room); `LimitRange` sets sane per-container defaults and bounds (so nobody has to think, and nobody can go rogue). Together they turn "please remember to set resources" from a hope into an enforced policy.

---

## Chunk 8 — Manufactured failure: rejected by quota

See the forcing function bite. With the ResourceQuota active, try to create a pod that would blow the memory cap. Create `too-big.yaml`:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: too-big
  namespace: webapp
spec:
  containers:
    - name: app
      image: nginx:1.27-alpine
      resources:
        requests:
          memory: "3Gi"        # request alone exceeds the 2Gi quota
        limits:
          memory: "3Gi"
```

**Predict:** rejected at creation, or created and then killed?

```bash
kubectl apply -f too-big.yaml
```

```
Error from server (Forbidden): error when creating "too-big.yaml": pods "too-big" is forbidden:
exceeded quota: webapp-quota, requested: requests.memory=3Gi, used: requests.memory=512Mi,
limited: requests.memory=2Gi
```

**Rejected at admission time** — the pod never gets created, and the error names the exact quota, what you asked for, what's used, and the cap. This is the *good* kind of failure: caught before anything runs, with a precise explanation. Same admission-time rejection family as Module 2's selector mismatch, now for resources.

---

## Chunk 9 — Clean end state

Keep the resource settings and guardrails; they matter for Module 9's autoscaler (the HPA needs requests to compute utilization). Confirm:

```bash
kubectl get limitrange,resourcequota
kubectl get pod -l app=webapp -o jsonpath='{.items[0].status.qosClass}{"\n"}'
kubectl get pod postgres-0 -o jsonpath='{.status.qosClass}{"\n"}'
```

```
NAME                             AGE
limitrange/webapp-limits         10m

NAME                             AGE
resourcequota/webapp-quota       8m

Burstable      # the app
Guaranteed     # postgres, protected
```

App pods Burstable (efficient, can burst), Postgres Guaranteed (protected), namespace fenced by LimitRange + ResourceQuota. That's a resource-disciplined cluster.

---

## Chunk 10 — Command cheat sheet

| Goal | Command |
|---|---|
| See a pod's requests/limits | `kubectl describe pod <n>` → Limits/Requests |
| Live resource usage | `kubectl top pods -l app=<l>` |
| Check a pod's QoS class | `kubectl get pod <n> -o jsonpath='{.status.qosClass}'` |
| QoS in a column | `kubectl get pods -o custom-columns=NAME:.metadata.name,QOS:.status.qosClass` |
| Spot an OOMKill | `kubectl describe pod <n>` → `Reason: OOMKilled`, exit `137` |
| Apply namespace defaults | `kubectl apply -f limitrange.yaml` |
| Cap namespace totals | `kubectl apply -f resourcequota.yaml` |
| See quota usage | `kubectl describe resourcequota <n>` |

**Signatures:** exit `137` = OOMKilled (memory). CPU over limit = throttled, stays `Running`.

---

## Chunk 11 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — requests, limits, and the asymmetry**
1. Add requests (`100m`/`64Mi`) and limits (`250m`/`128Mi`) to the app and confirm them with `describe`.
2. State exactly what happens when a container exceeds its CPU limit, versus its memory limit, and why the two differ.
3. Run the OOM-test pod, capture its `Reason` and exit code, and explain what those signify.

**Challenge B — QoS as a survival ranking**
1. Name the three QoS classes, the exact manifest condition that produces each, and their eviction order under memory pressure.
2. What QoS class is the app in, and why? Change Postgres to Guaranteed and prove it. Explain why a database *should* be Guaranteed.
3. A pod with no resources block lands in which class on a bare namespace — and which class *after* a LimitRange is applied? Explain the difference.

**Challenge C — guardrails**
1. Explain the difference between `LimitRange` and `ResourceQuota` in one sentence each.
2. With a ResourceQuota active, apply a pod requesting 3Gi against a 2Gi cap. Is it rejected at creation or killed later? Quote the field the error names.
3. Explain why, once a ResourceQuota exists, every pod must declare resources — and how a LimitRange makes that painless.

**Bonus question (mental model):** A node runs three pods: one Guaranteed, one Burstable, one BestEffort, all using similar actual memory. The node runs critically low on memory. In what order does Kubernetes evict them, and *why that order*? Then explain how this connects to the exit code `137` you saw in the OOM test — is a QoS eviction the same mechanism as hitting your own memory limit, or a different one?

---

*End of Module 8. Next: Module 9 — Scaling: Manual → Automatic, where we install metrics-server, drive the app under load, and watch a HorizontalPodAutoscaler add and remove replicas automatically based on the CPU requests we just defined — because an HPA is meaningless without the requests this module put in place.*
