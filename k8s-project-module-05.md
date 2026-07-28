# Module 5 — Adding Redis + Postgres: The Multi-Component App

> **Hands-on rule:** type every command. Until now the app has been alone. Real apps aren't — they lean on a cache and a database. This module deploys **Redis** and **Postgres** as their own Deployments and Services, then wires `webapp-api` to reach them **by DNS name** (`redis`, `postgres`) using the ConfigMaps and Secrets from Module 4. By the end, three components find and talk to each other with zero hardcoded IPs.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: `webapp` Deployment (3/3), `webapp` Service, `webapp-config` ConfigMap, `webapp-secret` Secret from Module 4. Check: `kubectl get deploy,svc,cm,secret`.
>
> **Scope note:** we deploy Redis and Postgres as plain **Deployments** here and *prove the app can reach them*. We deliberately do **not** write durable data yet — a plain Deployment's storage is ephemeral, so writing data now would teach the wrong lesson. Module 6 converts Postgres to a **StatefulSet** with real persistent storage; that's where data survives. This module is about wiring and service discovery.
>
> **New this module:** multi-Deployment topology, backing-service Services, cross-component DNS, init containers for startup ordering, and the env-var auto-injection collision that bites *everyone* exactly once.

---

## Chunk 1 — The topology we're building

Three components, each a Deployment + a Service:

```
                    ┌──────────────────┐
   port-forward →   │  webapp (API) x3 │
                    └────────┬─────────┘
                       │            │
                DNS: redis     DNS: postgres
                       │            │
              ┌────────▼───┐   ┌────▼─────────┐
              │  redis x1  │   │ postgres x1  │
              └────────────┘   └──────────────┘
```

The `webapp-api` pods reach the cache at the DNS name `redis` and the database at `postgres` — the exact service-discovery mechanism proved in Module 3 (Chunk 5). No IPs anywhere. Redis and Postgres run **one replica each** — you don't casually scale a database by adding replicas (that needs replication/clustering, well beyond this course), and a cache with N independent copies gives inconsistent hits. Single replica is correct here.

> **Mental model:** In Kubernetes, "how does service A find service B?" always has the same answer: **B has a Service, and A uses B's Service name as a hostname.** Every backing dependency — cache, database, message queue — follows this identical pattern. Learn it once for Redis and Postgres; it's the same for everything.

---

## Chunk 2 — Deploy Redis

Redis needs no custom image — the official `redis:7-alpine` is perfect. Create `redis.yaml` with **both** the Deployment and its Service in one file (the `---` separates two objects):

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: webapp
  labels:
    app: redis
spec:
  replicas: 1
  selector:
    matchLabels:
      app: redis
  template:
    metadata:
      labels:
        app: redis
    spec:
      containers:
        - name: redis
          image: redis:7-alpine
          ports:
            - containerPort: 6379
---
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: webapp
  labels:
    app: redis
spec:
  type: ClusterIP
  selector:
    app: redis
  ports:
    - port: 6379
      targetPort: 6379
```

Note the Service is named `redis` and selects `app: redis` — so the DNS name `redis` will resolve to these pods. Apply and verify:

```bash
kubectl apply -f redis.yaml
kubectl get deploy,svc,endpoints -l app=redis
```

```
NAME                    READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/redis   1/1     1            1           15s

NAME            TYPE        CLUSTER-IP     PORT(S)    AGE
service/redis   ClusterIP   10.104.30.11   6379/TCP   15s

NAME              ENDPOINTS         AGE
endpoints/redis   10.1.0.31:6379    15s
```

One endpoint — the selector found the pod. Prove Redis actually works using its own CLI inside the pod:

```bash
kubectl exec deploy/redis -- redis-cli ping
```

```
PONG
```

Redis is alive. Now prove *cross-component* reach — from a `webapp-api` pod, hit Redis by DNS name:

```bash
kubectl exec deploy/webapp -- nslookup redis
```

```
Name:      redis.webapp.svc.cluster.local
Address 1: 10.104.30.11 redis.webapp.svc.cluster.local
```

The name `redis` resolves from inside the app's pods. That's service discovery working across components.

---

## Chunk 3 — Deploy Postgres (with config from ConfigMap + Secret)

Postgres needs configuration: a database name, a user, and a password. This is exactly what Module 4 built — non-secret values (`POSTGRES_DB`, `POSTGRES_USER`) belong in the ConfigMap; the password belongs in the Secret. Reuse them.

First, add the Postgres non-secret settings to `configmap.yaml` — full file:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: webapp-config
  namespace: webapp
data:
  APP_VERSION: "3.0"
  APP_GREETING: "hello from a configmap"
  POSTGRES_DB: "webappdb"
  POSTGRES_USER: "webappuser"
  app.conf: |
    # webapp-api settings
    log_level = info
    max_connections = 100
```

The Secret already holds `DB_PASSWORD` from Module 4 — Postgres wants that same value under the env name `POSTGRES_PASSWORD`. Apply the updated ConfigMap:

```bash
kubectl apply -f configmap.yaml
```

Now `postgres.yaml` — Deployment + Service, pulling config from both sources:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: webapp
  labels:
    app: postgres
spec:
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - containerPort: 5432
          env:
            - name: POSTGRES_DB
              valueFrom:
                configMapKeyRef:
                  name: webapp-config
                  key: POSTGRES_DB
            - name: POSTGRES_USER
              valueFrom:
                configMapKeyRef:
                  name: webapp-config
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: webapp
  labels:
    app: postgres
spec:
  type: ClusterIP
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

Notice `POSTGRES_PASSWORD` comes from the Secret's `DB_PASSWORD` key — the env-var name and the Secret key don't have to match. Apply and watch it come up:

```bash
kubectl apply -f postgres.yaml
kubectl rollout status deployment/postgres
kubectl get pods -l app=postgres
```

```
NAME                        READY   STATUS    RESTARTS   AGE
postgres-6b7c8d9f5-k2xqp    1/1     Running   0          20s
```

Confirm Postgres came up with *your* config by reading its log and querying it with its own CLI:

```bash
kubectl logs deploy/postgres --tail=3
```

```
... database system is ready to accept connections
```

```bash
kubectl exec deploy/postgres -- psql -U webappuser -d webappdb -c '\l'
```

```
                                  List of databases
   Name    |   Owner    | Encoding | ... 
-----------+------------+----------+ ...
 webappdb  | webappuser | UTF8     | ...
```

`webappdb` owned by `webappuser` — created from the ConfigMap and Secret you wired. The database exists and accepts connections.

> **Forward reference (M6):** this Postgres is a plain Deployment. Its data lives in the container's writable layer — **delete the pod and every table vanishes.** That's unacceptable for a database, and it's the entire reason Module 6 exists: converting Postgres to a **StatefulSet** with a PersistentVolumeClaim so data outlives the pod. For now we're only proving connectivity, so ephemeral storage is fine.

---

## Chunk 4 — Wire the app to its dependencies

The app needs to *know* where Redis and Postgres live. Because of DNS, that's just two hostnames: `redis` and `postgres`. Add them to the ConfigMap as connection settings. Full `configmap.yaml` `data:` section:

```yaml
data:
  APP_VERSION: "3.0"
  APP_GREETING: "hello from a configmap"
  POSTGRES_DB: "webappdb"
  POSTGRES_USER: "webappuser"
  REDIS_HOST: "redis"
  POSTGRES_HOST: "postgres"
  app.conf: |
    # webapp-api settings
    log_level = info
    max_connections = 100
```

```bash
kubectl apply -f configmap.yaml
```

Now update the app to actually connect and report status. Replace `app.py` with this — it pings Redis and checks Postgres on a `/deps` route:

```python
from flask import Flask, jsonify
import os, socket

app = Flask(__name__)

@app.route("/")
def home():
    return jsonify(
        message="webapp-api is alive",
        version=os.environ.get("APP_VERSION", "1.0"),
        pod=socket.gethostname(),
    )

@app.route("/healthz")
def healthz():
    return jsonify(status="ok"), 200

@app.route("/deps")
def deps():
    result = {}
    # Redis
    try:
        import redis
        r = redis.Redis(host=os.environ.get("REDIS_HOST", "redis"), port=6379, socket_connect_timeout=2)
        r.ping()
        result["redis"] = "connected"
    except Exception as e:
        result["redis"] = f"error: {e}"
    # Postgres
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
        result["postgres"] = "connected"
    except Exception as e:
        result["postgres"] = f"error: {e}"
    return jsonify(result)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
```

Update `requirements.txt`:

```
flask==3.0.3
redis==5.0.8
psycopg[binary]==3.2.1
```

Rebuild and bump the tag so the rollout picks it up:

```bash
docker build -t webapp-api:1.2 .
```

Update the Deployment to `webapp-api:1.2` (keep the existing `envFrom` + `DB_PASSWORD` env). Full container spec:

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
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

The moment of truth — port-forward and hit `/deps`:

```bash
kubectl port-forward service/webapp 8080:80
# second terminal:
curl -s localhost:8080/deps ; echo
```

```
{"postgres":"connected","redis":"connected"}
```

**Both connected — by name, across components.** The app found Redis and Postgres through DNS, authenticated to Postgres with the Secret's password, all with zero IPs anywhere. That's a real multi-component app on Kubernetes. `Ctrl+C` the forward.

---

## Chunk 5 — Manufactured failure: the `REDIS_PORT` auto-injection collision

This one bites *everyone* exactly once, and it's maddening because your YAML looks perfect. Kubernetes **automatically injects environment variables** for every Service that existed when a pod started — e.g. for the `redis` Service it injects `REDIS_PORT`, `REDIS_SERVICE_HOST`, `REDIS_PORT_6379_TCP`, and more. If your app (or a library) expects `REDIS_PORT` to be a plain port number like `6379`, this silently breaks it — because Kubernetes sets `REDIS_PORT` to something like `tcp://10.104.30.11:6379`.

Prove the injection is happening. Look at what Kubernetes put in your app's environment:

```bash
kubectl exec deploy/webapp -- env | grep REDIS
```

```
REDIS_HOST=redis
REDIS_SERVICE_HOST=10.104.30.11
REDIS_PORT=tcp://10.104.30.11:6379
REDIS_SERVICE_PORT=6379
REDIS_PORT_6379_TCP=tcp://10.104.30.11:6379
REDIS_PORT_6379_TCP_ADDR=10.104.30.11
REDIS_PORT_6379_TCP_PORT=6379
```

See `REDIS_PORT=tcp://10.104.30.11:6379`? **That's not `6379`.** You put `REDIS_HOST=redis` in your ConfigMap and everything works — *but the instant you name a config key `REDIS_PORT` expecting `6379`*, Kubernetes' auto-injection collides with it and your value may be overridden or your app misparses the URL form.

Demonstrate the collision. Add `REDIS_PORT: "6379"` to the ConfigMap `data:` and apply, then restart and check:

```bash
# add REDIS_PORT: "6379" to configmap.yaml data:, then:
kubectl apply -f configmap.yaml
kubectl rollout restart deployment/webapp
kubectl rollout status deployment/webapp
kubectl exec deploy/webapp -- env | grep '^REDIS_PORT='
```

**Predict** what you'll see. Depending on injection ordering you may get the `tcp://...` form back, or your value — the point is it's *unreliable*, which is the failure: your config and Kubernetes are fighting over the same variable name.

**The fix, and the rule:** never name your own env var after the auto-injected pattern `<SERVICE>_PORT` / `<SERVICE>_SERVICE_HOST`. Use a distinct name. Remove `REDIS_PORT` from the ConfigMap and, if you need a port, call it something unambiguous like `REDIS_TARGET_PORT`. Then restart:

```bash
# remove REDIS_PORT from configmap.yaml, then:
kubectl apply -f configmap.yaml
kubectl rollout restart deployment/webapp
```

> **The rule to burn in:** Kubernetes auto-injects `<SERVICENAME>_SERVICE_HOST`, `<SERVICENAME>_SERVICE_PORT`, and `<SERVICENAME>_PORT` (uppercased, dashes→underscores) into every pod for Services that predate it. **Your own env-var names must never collide with these.** When in doubt, prefix your app's config vars (`APP_`, `WEBAPP_`) to stay clear. This is why our app uses `REDIS_HOST`, not `REDIS_PORT`, for the hostname.

---

## Chunk 6 — Init containers: startup ordering

Right now the app starts whether or not Postgres is ready — it just reports `error` on `/deps` until the DB comes up. Sometimes you want a pod to **wait** for a dependency before its main container starts. That's an **init container**: a container that runs to completion *before* the main container, and the pod won't proceed until it succeeds.

Add an init container that blocks until Postgres answers on 5432. Full pod spec:

```yaml
    spec:
      initContainers:
        - name: wait-for-postgres
          image: postgres:16-alpine
          command:
            - sh
            - -c
            - |
              until pg_isready -h postgres -p 5432; do
                echo "waiting for postgres..."
                sleep 2
              done
              echo "postgres is ready"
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
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
```

`pg_isready` ships with the postgres image — a tiny tool that checks if Postgres accepts connections. The init container loops until it does, then exits 0, letting the main container start. Apply and watch a pod go through the init phase:

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp --watch
```

```
NAME                       READY   STATUS     RESTARTS   AGE
webapp-...-newpod          0/1     Init:0/1   0          2s     # running init container
webapp-...-newpod          0/1     PodInitializing   0    6s     # init done, main starting
webapp-...-newpod          1/1     Running    0          9s
```

`Ctrl+C`. That `Init:0/1 → PodInitializing → Running` progression is the init container doing its job. See its output separately (init containers log independently):

```bash
kubectl logs deploy/webapp -c wait-for-postgres
```

```
postgres is ready
```

The `-c` flag selects a specific container in the pod — needed because the pod now has more than one. (Init containers are also where you'd run one-off setup: DB migrations, fetching config, warming a cache. We'll see the pattern again for migrations in Module 6.)

> **Init container vs readiness probe — don't confuse them:** an init container gates *pod startup* (runs once, before main). A readiness probe (Module 7) gates *traffic* to an already-running pod (runs continuously). Different jobs. Init = "don't start until X"; readiness = "don't send traffic until Y."

---

## Chunk 7 — Seeing the whole app at once

You now have a real system. View it whole:

```bash
kubectl get deploy,svc,pods
```

```
NAME                       READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/postgres   1/1     1            1           25m
deployment.apps/redis      1/1     1            1           35m
deployment.apps/webapp     3/3     3            3           1h

NAME                TYPE        CLUSTER-IP     PORT(S)    AGE
service/postgres    ClusterIP   10.104.55.7    5432/TCP   25m
service/redis       ClusterIP   10.104.30.11   6379/TCP   35m
service/webapp      ClusterIP   10.104.12.55   80/TCP     1h

NAME                            READY   STATUS    RESTARTS   AGE
pod/postgres-...                1/1     Running   0          25m
pod/redis-...                   1/1     Running   0          35m
pod/webapp-...                  1/1     Running   0          5m
pod/webapp-...                  1/1     Running   0          5m
pod/webapp-...                  1/1     Running   0          5m
```

Three Deployments, three Services, five pods — a cache, a database, and a 3-replica API that finds both by name. Trace the connectivity one more time to cement it:

```bash
kubectl exec deploy/webapp -- nslookup postgres | grep Address | tail -1
kubectl exec deploy/webapp -- nslookup redis | grep Address | tail -1
```

Both resolve. The app talks to its dependencies purely through Service DNS.

---

## Chunk 8 — Clean end state

Leave all three components running — Module 6 converts Postgres to a StatefulSet with real storage:

```bash
kubectl get deploy,svc,cm,secret
```

You should have: Deployments `webapp` (3/3), `redis` (1/1), `postgres` (1/1); Services `webapp`, `redis`, `postgres`; ConfigMap `webapp-config`; Secret `webapp-secret`. That's a wired, self-discovering multi-component app.

---

## Chunk 9 — Command cheat sheet

| Goal | Command |
|---|---|
| Apply multi-object file | `kubectl apply -f redis.yaml` (objects split by `---`) |
| Filter everything by label | `kubectl get deploy,svc,endpoints -l app=redis` |
| Test Redis from its pod | `kubectl exec deploy/redis -- redis-cli ping` |
| Query Postgres from its pod | `kubectl exec deploy/postgres -- psql -U <u> -d <db> -c '\l'` |
| Resolve a Service by DNS from another pod | `kubectl exec deploy/webapp -- nslookup postgres` |
| See auto-injected service env vars | `kubectl exec deploy/webapp -- env \| grep REDIS` |
| Logs of a specific container in a pod | `kubectl logs deploy/<n> -c <container>` |
| Watch init-container progress | `kubectl get pods -l app=webapp --watch` (`Init:0/1`) |
| Re-read config after ConfigMap change | `kubectl rollout restart deployment/<n>` |

---

## Chunk 10 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — deploy a backing service**
1. Deploy Redis (`redis:7-alpine`) as a 1-replica Deployment plus a ClusterIP Service, both in one file. Name the field that separates the two objects.
2. Prove Redis works using its own CLI from inside its pod.
3. From a `webapp` pod, resolve `redis` by DNS. Write out its fully-qualified name.

**Challenge B — wire config across components**
1. Deploy Postgres, feeding `POSTGRES_DB` and `POSTGRES_USER` from the ConfigMap and `POSTGRES_PASSWORD` from the Secret's `DB_PASSWORD` key. Explain why the env name and Secret key are allowed to differ.
2. Confirm the database was created with your configured name using `psql` from inside the pod.
3. Hit the app's `/deps` route via port-forward and show both dependencies connected. State what mechanism let the app find them without IPs.

**Challenge C — the collision & ordering**
1. Explain the `REDIS_PORT` auto-injection collision: what does Kubernetes inject, why does naming your own key `REDIS_PORT` break things, and what naming rule avoids it?
2. Add an init container that blocks the app until Postgres is ready. Name the three pod statuses you'd see in order during startup, and the flag that reads the init container's logs.
3. State the one-sentence difference between an init container and a readiness probe.

**Bonus question (mental model):** You delete the Postgres pod. Within seconds a new one appears (the Deployment self-heals). You connect and find the `webappdb` database exists — but any *table you had created is gone*. Explain why the database exists but the tables don't, and name the Module-6 object that fixes this. Then explain why Redis losing its data on restart is *less* of a problem than Postgres doing so.

---

*End of Module 5. Next: Module 6 — State That Survives: Storage, where we confront the ephemeral-data problem head-on — PersistentVolumes, PersistentVolumeClaims, StorageClasses, and converting Postgres into a StatefulSet whose data outlives any pod, then running a database migration as a Job.*
