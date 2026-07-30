# Module 7 — Health & Self-Healing: Probes

> **Hands-on rule:** type every command. Kubernetes already restarts *crashed* pods — you saw that in Module 2. But a pod can be "Running" and completely broken: deadlocked, wedged, or still warming up and not ready for traffic. Kubernetes can't read your app's mind. **Probes** are how you teach it the difference between "the process is alive" and "the app actually works." This module wires up **liveness**, **readiness**, and **startup** probes using the `/healthz` route we've carried since Module 2, then breaks them on purpose to watch each one act.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: `webapp` (3/3), `redis` (1/1) Deployments, `postgres` StatefulSet (1/1), Services, ConfigMap, Secret from Module 6. Check: `kubectl get deploy,statefulset,svc`.
>
> **Reaching the app:** `kubectl port-forward` as always.
>
> **New this module:** liveness / readiness / startup probes, probe types (httpGet, exec, tcpSocket), timing knobs, and how readiness silently pulls a pod out of a Service's Endpoints.

---

## Chunk 1 — Three questions Kubernetes needs answered

A container being `Running` means only one thing: its process hasn't exited. It says nothing about whether the app inside is *working*. Kubernetes uses three distinct probes to answer three distinct questions:

- **Liveness** — *"Is this app wedged and beyond recovery?"* If the liveness probe fails, Kubernetes **kills and restarts the container**. This is the cure for deadlocks and hangs that don't crash the process.
- **Readiness** — *"Is this app ready to receive traffic right now?"* If the readiness probe fails, Kubernetes **removes the pod from its Service's Endpoints** — no restart, just no traffic — until it passes again. This is the cure for "started but still warming up" and "temporarily overloaded."
- **Startup** — *"Has this slow-starting app finished booting yet?"* While it runs, liveness and readiness are **held off**, so a slow boot isn't mistaken for a failure and killed prematurely.

> **Mental model:** liveness is a **defibrillator** (restart the wedged thing), readiness is a **doorman** (stop sending guests until the room is ready), startup is a **grace period** (don't judge the app until it's finished waking up). They act on different levers — liveness *restarts*, readiness *withholds traffic*, startup *delays the other two*. Confusing which lever a probe pulls is the classic probe mistake.

The reflex to burn in: **liveness failing → pod restarts (RESTARTS climbs); readiness failing → pod leaves Endpoints (traffic stops, no restart).**

---

## Chunk 2 — Add a liveness probe

Your app has a `/healthz` route returning `200 OK` (Module 2). That's the natural liveness target. Add a liveness probe to the container. Full container spec:

```yaml
      containers:
        - name: webapp-api
          image: webapp-api:1.2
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
          volumeMounts:
            - name: config-volume
              mountPath: /etc/webapp
          livenessProbe:
            httpGet:
              path: /healthz
              port: 5000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
```

Decode every timing knob — you'll tune these constantly:
- **`httpGet: path/port`** — probe type: Kubernetes makes an HTTP GET to `:5000/healthz`. A `2xx`/`3xx` response = pass; anything else or no response = fail.
- **`initialDelaySeconds: 5`** — wait 5s after the container starts before the first probe (give it time to boot).
- **`periodSeconds: 10`** — probe every 10s.
- **`timeoutSeconds: 2`** — a probe that takes >2s counts as a failure.
- **`failureThreshold: 3`** — 3 consecutive failures before Kubernetes acts (restarts, for liveness).

So a truly wedged app is restarted after roughly `initialDelay + 3×period` ≈ 35s. Apply and confirm the probe is registered:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl describe pod -l app=webapp | grep -A1 Liveness
```

```
    Liveness:  http-get http://:5000/healthz delay=5s timeout=2s period=10s #success=1 #failure=3
```

The probe is live. A healthy `/healthz` keeps it passing silently — the value shows up only when things go wrong, which we'll arrange in Chunk 5.

---

## Chunk 3 — Add a readiness probe

Liveness and readiness often hit the *same* endpoint but mean different things. A subtle but important pattern: **readiness should reflect whether the app can actually serve**, which sometimes means checking dependencies. Give the app a readiness route that only passes if it can reach Postgres — so a pod that can't reach the DB is pulled from traffic instead of serving errors.

Add a `/ready` route to `app.py` (alongside the existing routes):

```python
@app.route("/ready")
def ready():
    # readiness: only "ready" if we can reach Postgres
    try:
        import psycopg
        conn = psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            dbname=os.environ.get("POSTGRES_DB", "webappdb"),
            user=os.environ.get("POSTGRES_USER", "webappuser"),
            password=os.environ.get("DB_PASSWORD", ""),
            connect_timeout=2,
        )
        conn.close()
        return jsonify(ready=True), 200
    except Exception as e:
        return jsonify(ready=False, reason=str(e)), 503
```

Note the deliberate design: `/healthz` (liveness) checks only *this process* — it must **not** depend on the DB, or a DB blip would restart every app pod pointlessly. `/ready` (readiness) *does* check the DB — because a pod that can't reach the DB shouldn't get traffic, but also shouldn't be killed. **This split is the single most important probe design principle.** Rebuild:

```bash
docker build -t webapp-api:1.3 .
```

Update the Deployment to `1.3` and add the readiness probe next to liveness:

```yaml
          livenessProbe:
            httpGet:
              path: /healthz
              port: 5000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /ready
              port: 5000
            initialDelaySeconds: 3
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
```

(Change the image to `webapp-api:1.3` too.) Apply and watch:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl get pods -l app=webapp
```

```
NAME                       READY   STATUS    RESTARTS   AGE
webapp-...-aaaa            1/1     Running   0          40s
webapp-...-bbbb            1/1     Running   0          38s
webapp-...-cccc            1/1     Running   0          36s
```

`READY 1/1` means the readiness probe passes — the pod reached Postgres and is in the Service's Endpoints. Confirm the Endpoints match:

```bash
kubectl get endpoints webapp
```

```
NAME     ENDPOINTS                                        AGE
webapp   10.1.0.41:5000,10.1.0.42:5000,10.1.0.43:5000     4h
```

Three ready pods, three Endpoints. Now let's make readiness *do* something.

---

## Chunk 4 — Watch readiness pull a pod from traffic

Break the dependency and watch readiness react — without any pod restarting. Scale Postgres down so the app can't reach it:

```bash
kubectl scale statefulset postgres --replicas=0
```

Wait ~15s (a few probe cycles), then look:

```bash
kubectl get pods -l app=webapp
```

```
NAME                       READY   STATUS    RESTARTS   AGE
webapp-...-aaaa            0/1     Running   0          6m
webapp-...-bbbb            0/1     Running   0          6m
webapp-...-cccc            0/1     Running   0          6m
```

**`READY 0/1` — but `STATUS` is still `Running` and `RESTARTS` is still `0`.** The readiness probe failed (can't reach Postgres), so Kubernetes marked the pods *not ready* — but did **not** restart them, because liveness (`/healthz`, DB-independent) still passes. Now the crucial consequence:

```bash
kubectl get endpoints webapp
```

```
NAME     ENDPOINTS   AGE
webapp   <none>      4h
```

**Empty Endpoints.** All three pods were pulled from the Service — traffic would now get nothing rather than DB errors. This is readiness working exactly as designed: withhold traffic from pods that can't serve, keep them alive so they recover automatically. Restore Postgres:

```bash
kubectl scale statefulset postgres --replicas=1
kubectl rollout status statefulset postgres
```

Wait a few probe cycles, then confirm recovery — no manual intervention, no restarts:

```bash
kubectl get pods -l app=webapp
kubectl get endpoints webapp
```

```
NAME                       READY   STATUS    RESTARTS   AGE
webapp-...-aaaa            1/1     Running   0          9m

NAME     ENDPOINTS                                        AGE
webapp   10.1.0.41:5000,10.1.0.42:5000,10.1.0.43:5000     4h
```

Back to `1/1` and back in Endpoints, RESTARTS still 0. **The pods healed themselves the moment the dependency returned** — that's the readiness doorman reopening the door. Contrast this with what liveness would have done: kill and restart. Readiness is the gentler, correct tool for transient dependency issues.

---

## Chunk 5 — Manufactured failure: a liveness probe that kills the pod

Now see liveness pull *its* lever — restart. We'll point liveness at a path that doesn't exist, so it always fails, and watch RESTARTS climb. Temporarily change the liveness probe's path to a bad route:

```yaml
          livenessProbe:
            httpGet:
              path: /this-route-does-not-exist
              port: 5000
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
```

**Predict:** what climbs, and what does `describe` show?

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp --watch
```

```
NAME              READY   STATUS    RESTARTS   AGE
webapp-...-xxxx   1/1     Running   0          20s
webapp-...-xxxx   1/1     Running   1          40s      # first restart
webapp-...-xxxx   0/1     Running   1          41s
webapp-...-xxxx   1/1     Running   2          80s      # again...
```

`Ctrl+C`. **RESTARTS climbs** — the liveness probe returns 404, Kubernetes counts 3 failures, decides the container is wedged, and restarts it. Read the evidence:

```bash
kubectl describe pod -l app=webapp | grep -A3 Events | tail -5
```

```
Events:
  Warning  Unhealthy  ...  kubelet  Liveness probe failed: HTTP probe returned statusCode: 404
  Normal   Killing    ...  kubelet  Container webapp-api failed liveness probe, will be restarted
```

`Liveness probe failed ... will be restarted` — stated plainly. This is the danger of a badly configured liveness probe: it will restart a *perfectly healthy* app in a loop, an outage you inflicted on yourself. **A too-aggressive liveness probe is worse than none.** Fix it back to `/healthz`:

```yaml
          livenessProbe:
            httpGet:
              path: /healthz
              port: 5000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

RESTARTS stabilizes. Lesson locked: **liveness = restart lever, readiness = traffic lever.** You just saw both pull.

---

## Chunk 6 — Startup probes: for slow boots

Some apps take a long time to start (JVM warmup, loading a big model). If liveness starts probing during that boot, it may fail 3 times and kill the app *before it ever finishes starting* — a restart loop that never lets the app live. The **startup probe** solves this: while it runs, liveness and readiness are suspended. Once it passes once, they take over.

Add a startup probe with a generous budget. Full probe block:

```yaml
          startupProbe:
            httpGet:
              path: /healthz
              port: 5000
            periodSeconds: 5
            failureThreshold: 30      # 30 × 5s = up to 150s to start
          livenessProbe:
            httpGet:
              path: /healthz
              port: 5000
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /ready
              port: 5000
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
```

The math to internalize: **startup gives `failureThreshold × periodSeconds` for the app to boot** (here 150s). During that window, liveness can't kill it. After it passes, liveness's *own* (tighter) thresholds apply for the rest of the pod's life. Notice we dropped `initialDelaySeconds` from liveness — with a startup probe you don't need it; the startup probe *is* the boot grace period.

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl describe pod -l app=webapp | grep -A1 Startup
```

```
    Startup:  http-get http://:5000/healthz delay=0s timeout=1s period=5s #success=1 #failure=30
```

> **The pattern to remember:** slow-starting app → **startup probe with a big `failureThreshold`** to cover the worst-case boot, plus a **tight liveness probe** for fast detection once running. The startup probe protects the boot; the liveness probe guards the run. This combination is the professional default for anything that isn't instant to start.

---

## Chunk 7 — Probe types beyond httpGet

`httpGet` is most common, but two others matter:

**`exec`** — runs a command inside the container; exit 0 = pass. Perfect for things with no HTTP endpoint, like Redis or Postgres. Example readiness probe for the Redis Deployment (`redis.yaml`):

```yaml
          readinessProbe:
            exec:
              command: ["redis-cli", "ping"]
            periodSeconds: 5
```

`redis-cli ping` returns `PONG` and exit 0 when Redis is healthy. **`tcpSocket`** — just checks a port is open (no request sent); useful when "the port accepts connections" is enough. Add an `exec` readiness probe to Redis and apply:

```bash
kubectl apply -f redis.yaml
kubectl describe pod -l app=redis | grep -A1 Readiness
```

```
    Readiness:  exec [redis-cli ping] delay=0s timeout=1s period=5s #success=1 #failure=3
```

Now every component has appropriate health checking: the app via HTTP (`/healthz`, `/ready`), Redis via `exec`. Postgres already gets startup gating from its own readiness in production setups; for this course the app's `/ready` DB-check covers the important case.

> **Choosing a probe type:** HTTP endpoint available → `httpGet`. A CLI health command (databases, caches) → `exec`. Only need "is the port up?" → `tcpSocket`. Match the probe to how the app actually signals health.

---

## Chunk 8 — The full picture

Confirm the app now has all three probes and is healthy:

```bash
kubectl describe pod -l app=webapp | grep -E 'Startup:|Liveness:|Readiness:'
```

```
    Startup:    http-get http://:5000/healthz delay=0s timeout=1s period=5s #success=1 #failure=30
    Liveness:   http-get http://:5000/healthz delay=0s timeout=2s period=10s #success=1 #failure=3
    Readiness:  http-get http://:5000/ready delay=0s timeout=2s period=5s #success=1 #failure=3
```

```bash
kubectl get pods -l app=webapp
kubectl port-forward service/webapp 8080:80
# second terminal:
curl -s localhost:8080/healthz ; echo
curl -s localhost:8080/ready ; echo
```

```
{"status":"ok"}
{"ready":true}
```

`Ctrl+C`. Startup guards the boot, liveness restarts a wedged app, readiness withholds traffic when the DB is unreachable — three levers, each pulling the right thing.

---

## Chunk 9 — Command cheat sheet

| Goal | Command |
|---|---|
| See a pod's probes | `kubectl describe pod -l app=<l>` → `Startup/Liveness/Readiness` |
| Watch restarts (liveness acting) | `kubectl get pods -l app=<l> --watch` (RESTARTS climbs) |
| Watch readiness (traffic gating) | `kubectl get pods -l app=<l>` (READY 0/1) + `kubectl get endpoints <svc>` |
| Read probe failure events | `kubectl describe pod -l app=<l>` → Events |
| Simulate dependency loss | `kubectl scale statefulset postgres --replicas=0` |
| httpGet probe | `livenessProbe: httpGet: {path, port}` |
| exec probe | `readinessProbe: exec: {command: [...]}` |
| tcpSocket probe | `readinessProbe: tcpSocket: {port}` |

**Probe timing knobs:** `initialDelaySeconds`, `periodSeconds`, `timeoutSeconds`, `failureThreshold`, `successThreshold`.

---

## Chunk 10 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — the two levers**
1. Add a liveness probe on `/healthz` and a readiness probe on `/ready` to the app. State, for each, exactly what Kubernetes does when it fails.
2. Scale Postgres to 0 and wait. What does `READY` show, what does `RESTARTS` show, and what happens to the Service's Endpoints? Explain why liveness did *not* fire.
3. Restore Postgres and confirm the pods recover with no restarts. Name the probe responsible.

**Challenge B — the self-inflicted outage**
1. Point the liveness probe at a nonexistent path and apply. Which column climbs, and what does `describe` → Events say?
2. Explain in one sentence why a too-aggressive liveness probe is more dangerous than no liveness probe.
3. Restore it.

**Challenge C — slow boots & probe types**
1. Add a startup probe with `failureThreshold: 30` and `periodSeconds: 5`. Compute the maximum boot time it tolerates, and explain what it suspends while running.
2. Why should `/healthz` (liveness) *not* check the database, while `/ready` (readiness) *should*?
3. Give the right probe type for: an app with an HTTP health endpoint; Redis; and "just confirm the port is open."

**Bonus question (mental model):** Two pods behind the `webapp` Service. Pod A's liveness probe fails; pod B's readiness probe fails. Describe what happens to each pod (restart? traffic?), what `kubectl get pods` shows for each (RESTARTS, READY), and what `kubectl get endpoints webapp` shows. Then explain which failure a *user* hitting the Service would never notice, and why.

---

*End of Module 7. Next: Module 8 — Resource Management & QoS, our first deep-dive spike: requests and limits, the three Quality-of-Service classes, what actually happens during an OOMKill, and why the pod Kubernetes evicts under pressure depends on choices you made in your manifest.*
