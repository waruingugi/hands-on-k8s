# Module 6 — State That Survives: Storage

> **Hands-on rule:** type every command. Module 5 ended with a warning made real: delete the Postgres pod and every table vanishes, because a plain Deployment's storage dies with the container. This module fixes that permanently. We meet **PersistentVolumes**, **PersistentVolumeClaims**, and **StorageClasses**, watch data *not* survive, then convert Postgres to a **StatefulSet** with a claim so its data outlives any pod — and prove it by killing the pod and finding the data intact.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: `webapp` (3/3), `redis` (1/1), `postgres` (1/1) Deployments + Services, `webapp-config`, `webapp-secret` from Module 5. Check: `kubectl get deploy,svc`.
>
> **Reaching the app:** `kubectl port-forward` as always.
>
> **New this module:** volumes vs persistent volumes, PVC/PV/StorageClass, `emptyDir`, StatefulSets, `volumeClaimTemplates`, stable pod identity, headless Services, and a migration run as a **Job**.

---

## Chunk 1 — Prove the problem: data dies with the pod

Before fixing anything, *feel* the pain. Create a table and a row in the current (ephemeral) Postgres:

```bash
kubectl exec deploy/postgres -- psql -U webappuser -d webappdb -c \
  "CREATE TABLE visits (id serial PRIMARY KEY, note text); INSERT INTO visits (note) VALUES ('before delete');"
```

```
CREATE TABLE
INSERT 0 1
```

Confirm it's there:

```bash
kubectl exec deploy/postgres -- psql -U webappuser -d webappdb -c "SELECT * FROM visits;"
```

```
 id |     note      
----+---------------
  1 | before delete
(1 row)
```

Now delete the pod. The Deployment will self-heal — a new pod appears in seconds. **Predict:** will your table survive?

```bash
kubectl delete pod -l app=postgres
kubectl rollout status deployment/postgres
kubectl exec deploy/postgres -- psql -U webappuser -d webappdb -c "SELECT * FROM visits;"
```

```
ERROR:  relation "visits" does not exist
```

**Gone.** The database `webappdb` exists again (Postgres recreates it from the env vars on startup), but your table and row are gone — they lived in the dead pod's writable layer. This is exactly why you *never* run a real database as a plain Deployment. Fixing this is the whole module.

> **Mental model:** A container's filesystem is disposable — born with the container, dies with it. To keep data, you must attach storage that has a **lifecycle independent of the pod**. Kubernetes' name for that independent storage is a **PersistentVolume**, and a pod requests it via a **PersistentVolumeClaim**. Claim is the request; Volume is the fulfillment.

---

## Chunk 2 — The simplest volume: `emptyDir` (and why it's not enough)

Not all volumes persist. The simplest, `emptyDir`, is scratch space shared by containers *in the same pod* — but it still dies with the pod. Worth seeing once so you know what "not persistent" looks like, and because sidecars and caches use it legitimately.

You won't add this to the app permanently — just observe the concept. An `emptyDir` volume looks like:

```yaml
      volumes:
        - name: scratch
          emptyDir: {}
```

Mounted into a container, it's a normal writable directory — but it's tied to the pod. Delete the pod, the `emptyDir` is gone. Use `emptyDir` for genuinely temporary data (a scratch cache, a place two containers in one pod swap files). **Never** for anything you need to survive a restart. That's the job of persistent volumes, next.

---

## Chunk 3 — StorageClass: who provisions the disk

Before claiming storage, know *what fulfills the claim*. A **StorageClass** describes a *kind* of storage and, crucially, a **provisioner** that creates real disks on demand (dynamic provisioning). Docker Desktop ships one:

```bash
kubectl get storageclass
```

```
NAME                 PROVISIONER          RECLAIMPOLICY   VOLUMEBINDINGMODE   AGE
hostpath (default)   docker.io/hostpath   Delete          Immediate           60d
```

- **`hostpath`** — Docker Desktop's provisioner; it carves storage out of the VM's disk. `(default)` means claims that don't name a class get this one.
- **`RECLAIMPOLICY: Delete`** — when a claim is deleted, the underlying volume is deleted too. (On real clusters you often set `Retain` for databases so a fumbled `delete` doesn't erase data.)
- **`VOLUMEBINDINGMODE: Immediate`** — the volume is provisioned as soon as the claim is created.

> **The dynamic-provisioning chain:** you create a **PVC** ("I want 1Gi") → the StorageClass's **provisioner** creates a matching **PV** (the actual disk) → Kubernetes **binds** the PVC to that PV → your pod mounts the PVC. On cloud clusters the provisioner calls AWS EBS / GCE PD / Azure Disk. On Docker Desktop it uses hostpath. The workflow is identical everywhere — only the provisioner differs. That portability is the point of the abstraction.

---

## Chunk 4 — A PersistentVolumeClaim, standalone

See the claim→bind mechanic in isolation before folding it into Postgres. Create `pvc-demo.yaml`:

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: demo-claim
  namespace: webapp
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
```

Three fields carry the meaning:
- **`accessModes: ReadWriteOnce`** (RWO) — the volume can be mounted read-write by **one node** at a time. This is the common case and what block storage (EBS, hostpath) supports. Other modes: `ReadOnlyMany`, `ReadWriteMany` (needs networked storage like NFS).
- **`resources.requests.storage: 1Gi`** — how much you want.
- No `storageClassName` → the default (`hostpath`) fulfills it.

```bash
kubectl apply -f pvc-demo.yaml
kubectl get pvc,pv
```

```
NAME                               STATUS   VOLUME        CAPACITY   ACCESS MODES   STORAGECLASS   AGE
persistentvolumeclaim/demo-claim   Bound    pvc-a1b2...   1Gi        RWO            hostpath       4s

NAME             CAPACITY   ACCESS MODES   RECLAIM POLICY   STATUS   CLAIM                    STORAGECLASS   AGE
persistentvolume/pvc-a1b2...  1Gi         RWO             Delete           Bound    webapp/demo-claim        hostpath       4s
```

**Read the binding:** you created only the *claim*, but a **PV appeared automatically** (dynamic provisioning) and the PVC's `STATUS` is `Bound` to it. The PV's `CLAIM` column points back at `webapp/demo-claim`. Claim and volume are now married. Delete the claim and watch the PV go too (because `RECLAIMPOLICY: Delete`):

```bash
kubectl delete pvc demo-claim
kubectl get pv
```

```
No resources found
```

The PV vanished with the claim. Good — now do it for real with Postgres.

---

## Chunk 5 — Why a StatefulSet, not a Deployment-with-a-PVC

You *could* bolt a PVC onto the Postgres Deployment. For a single replica it'd even work. But databases have needs Deployments don't serve, and Kubernetes has a purpose-built controller — the **StatefulSet** — for exactly this. The differences that matter:

| | Deployment | StatefulSet |
|---|---|---|
| Pod names | random (`postgres-6b7c-k2xqp`) | **stable, ordinal** (`postgres-0`, `postgres-1`) |
| Storage | shared/none | **one PVC per pod**, via `volumeClaimTemplates` |
| Pod identity across restarts | new identity each time | **same name, same PVC** re-attached |
| Startup/scaling order | all at once | **ordered** (`-0` before `-1`) |

> **Mental model:** A Deployment treats pods as *interchangeable cattle* — any one is as good as another. A StatefulSet treats them as *named pets* — `postgres-0` is a specific identity with its *own* durable disk that follows it across restarts. Databases, message brokers, anything with per-instance state wants to be a pet. That stable-name-plus-own-PVC pairing is the entire reason StatefulSets exist.

StatefulSets also need a **headless Service** (a Service with `clusterIP: None`) to give each pod a stable DNS name like `postgres-0.postgres`. We'll create both.

---

## Chunk 6 — Convert Postgres to a StatefulSet

First remove the old Deployment-based Postgres (its Service we'll replace with a headless one):

```bash
kubectl delete deploy postgres
kubectl delete svc postgres
```

Now `postgres-statefulset.yaml` — the headless Service plus the StatefulSet, in one file:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: webapp
  labels:
    app: postgres
spec:
  clusterIP: None          # headless: no load-balancing VIP, gives per-pod DNS
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: webapp
spec:
  serviceName: postgres    # ties the StatefulSet to the headless Service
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
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
  volumeClaimTemplates:
    - metadata:
        name: pgdata
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 1Gi
```

The three new pieces that make this a StatefulSet:
- **`clusterIP: None`** on the Service — headless, so DNS returns pod IPs directly and each pod gets `postgres-0.postgres`.
- **`serviceName: postgres`** — links the StatefulSet to that headless Service.
- **`volumeClaimTemplates`** — the magic. The StatefulSet creates *one PVC per pod* from this template. Pod `postgres-0` gets a PVC named `pgdata-postgres-0`, mounted at the Postgres data directory.
- **`PGDATA`** subdirectory — a Postgres-on-Kubernetes quirk: point `PGDATA` at a *subdirectory* of the mount, not the mount root, to avoid the `lost+found` conflict some volumes create.

Apply and watch the ordered, named startup:

```bash
kubectl apply -f postgres-statefulset.yaml
kubectl get pods -l app=postgres --watch
```

```
NAME         READY   STATUS    RESTARTS   AGE
postgres-0   0/1     Pending   0          2s
postgres-0   0/1     ContainerCreating   0   4s
postgres-0   1/1     Running   0          12s
```

`Ctrl+C`. **The pod is named `postgres-0`** — stable and ordinal, not random. And a PVC was auto-created for it:

```bash
kubectl get pvc
```

```
NAME                STATUS   VOLUME        CAPACITY   ACCESS MODES   STORAGECLASS   AGE
pgdata-postgres-0   Bound    pvc-c3d4...   1Gi        RWO            hostpath       30s
```

`pgdata-postgres-0` — the `volumeClaimTemplate` name (`pgdata`) plus the pod name (`postgres-0`). This PVC belongs to this pod forever.

---

## Chunk 7 — Prove data survives: kill the pod, keep the table

The payoff. Recreate the table, then destroy the pod and check.

```bash
kubectl exec postgres-0 -- psql -U webappuser -d webappdb -c \
  "CREATE TABLE visits (id serial PRIMARY KEY, note text); INSERT INTO visits (note) VALUES ('persisted!');"
kubectl exec postgres-0 -- psql -U webappuser -d webappdb -c "SELECT * FROM visits;"
```

```
 id |    note    
----+------------
  1 | persisted!
(1 row)
```

Now delete the pod. The StatefulSet recreates it with the **same name** and **re-attaches the same PVC**:

```bash
kubectl delete pod postgres-0
kubectl get pods -l app=postgres --watch
```

Wait for `postgres-0` to return to `1/1` (`Ctrl+C`), then the moment of truth:

```bash
kubectl exec postgres-0 -- psql -U webappuser -d webappdb -c "SELECT * FROM visits;"
```

```
 id |    note    
----+------------
  1 | persisted!
(1 row)
```

**The table survived.** Same pod name, same disk, data intact — because the PVC outlived the pod and got re-mounted. Compare to Chunk 1, where the identical `delete pod` wiped everything. That difference — ephemeral container storage vs a PVC with an independent lifecycle — is the whole point of persistent storage. Confirm the app still reaches it (address `postgres` still resolves, now via the headless Service):

```bash
kubectl port-forward service/webapp 8080:80
# second terminal:
curl -s localhost:8080/deps ; echo
```

```
{"postgres":"connected","redis":"connected"}
```

`Ctrl+C`. Wiring unchanged — the app doesn't know or care that Postgres became a StatefulSet; it still finds it at `postgres`.

---

## Chunk 8 — Running a migration as a Job

Schema changes (migrations) are one-off tasks, not long-running services — so they don't belong in a Deployment. Kubernetes has a controller for run-to-completion work: the **Job**. A Job runs a pod until its command succeeds (exit 0), then stops — perfect for a migration.

Create `migration-job.yaml`:

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: db-migrate-001
  namespace: webapp
spec:
  backoffLimit: 3
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: migrate
          image: postgres:16-alpine
          env:
            - name: PGPASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
          command:
            - sh
            - -c
            - |
              psql -h postgres -U webappuser -d webappdb -c \
              "CREATE TABLE IF NOT EXISTS migrations (id serial PRIMARY KEY, name text, applied_at timestamptz DEFAULT now());"
              psql -h postgres -U webappuser -d webappdb -c \
              "INSERT INTO migrations (name) VALUES ('001-create-migrations-table');"
              echo "migration 001 applied"
```

Key fields: **`restartPolicy: Never`** (Jobs don't restart the container in place; on failure the Job creates a *new* pod), **`backoffLimit: 3`** (retry up to 3 times before marking the Job failed), and `PGPASSWORD` from the Secret so `psql` authenticates non-interactively. Run it:

```bash
kubectl apply -f migration-job.yaml
kubectl get jobs
```

```
NAME             STATUS     COMPLETIONS   DURATION   AGE
db-migrate-001   Running    0/1           3s         3s
```

Watch it complete and read its output:

```bash
kubectl get jobs --watch          # wait for COMPLETIONS 1/1, then Ctrl+C
kubectl logs job/db-migrate-001
```

```
CREATE TABLE
INSERT 0 1
migration 001 applied
```

Confirm the schema landed in the persistent database:

```bash
kubectl exec postgres-0 -- psql -U webappuser -d webappdb -c "SELECT name, applied_at FROM migrations;"
```

```
            name             |          applied_at           
-----------------------------+-------------------------------
 001-create-migrations-table | 2026-...
```

A completed Job's pod sticks around (so you can read logs) until you clean it up:

```bash
kubectl delete job db-migrate-001
```

> **The migration-rollback trap (callback to Module 2):** rolling your *app* back to an older version does **not** undo a migration — the schema change persists in the PVC. If v2 added a column and you roll the app to v1, the column stays. This is why real teams use expansion/contraction migrations (add-but-don't-break, deploy, then remove later) rather than destructive schema changes tied to a single release. Application rollback ≠ data rollback — now you've seen both halves.

---

## Chunk 9 — Inspecting storage

The commands you'll reach for when storage misbehaves:

```bash
kubectl get pvc                                    # claims and their bound status
kubectl get pv                                     # the actual volumes
kubectl describe pvc pgdata-postgres-0             # events: provisioning, binding, mount errors
kubectl describe statefulset postgres              # replicas, the claim template, update strategy
```

A `PVC` stuck in `Pending` is the classic storage failure — usually no StorageClass can satisfy it (wrong class name, or no provisioner). `describe pvc` names the reason in its Events, same reflex as everywhere else. And note the deletion asymmetry that protects you:

```bash
kubectl delete statefulset postgres    # deletes the pods...
kubectl get pvc                         # ...but the PVCs REMAIN
```

**Deleting a StatefulSet does *not* delete its PVCs** — by design, so you don't lose a database by removing its controller. You'd re-create the StatefulSet and it re-binds the existing `pgdata-postgres-0`. To truly erase the data you must delete the PVC explicitly. (Don't run the delete above unless you want to test recreation — if you did, `kubectl apply -f postgres-statefulset.yaml` brings it back bound to the same data.)

---

## Chunk 10 — Clean end state

Postgres is now a StatefulSet with durable storage; Redis and the app are unchanged. Confirm:

```bash
kubectl get statefulset,deploy,svc,pvc
```

```
NAME                        READY   AGE
statefulset.apps/postgres   1/1     20m

NAME                     READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/redis    1/1     1            1           2h
deployment.apps/webapp   3/3     3            3           3h

NAME                TYPE        CLUSTER-IP     PORT(S)    AGE
service/postgres    ClusterIP   None           5432/TCP   20m     # headless
service/redis       ClusterIP   10.104.30.11   6379/TCP   2h
service/webapp      ClusterIP   10.104.12.55   80/TCP     3h

NAME                              STATUS   VOLUME        CAPACITY   STORAGECLASS   AGE
persistentvolumeclaim/pgdata-postgres-0   Bound   pvc-c3d4...   1Gi   hostpath   20m
```

Note `postgres` Service shows `CLUSTER-IP: None` — that's the headless Service, correct for a StatefulSet. A database whose data now survives anything short of deleting its PVC.

---

## Chunk 11 — Command cheat sheet

| Goal | Command |
|---|---|
| List storage classes | `kubectl get storageclass` |
| List claims and volumes | `kubectl get pvc,pv` |
| Diagnose a claim (Pending, etc.) | `kubectl describe pvc <n>` |
| Apply a StatefulSet + headless svc | `kubectl apply -f postgres-statefulset.yaml` |
| StatefulSet detail | `kubectl describe statefulset <n>` |
| Exec into an ordinal pod | `kubectl exec postgres-0 -- <cmd>` |
| Run a one-off task | `kubectl apply -f <job>.yaml` (kind: Job) |
| List jobs | `kubectl get jobs` |
| Read a job's output | `kubectl logs job/<n>` |
| Delete a completed job | `kubectl delete job <n>` |
| Delete StatefulSet (keeps PVCs) | `kubectl delete statefulset <n>` |

---

## Chunk 12 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — feel the problem, then fix it**
1. In the persistent Postgres, create a table with one row.
2. Delete pod `postgres-0`, wait for it to return, and confirm the row survived. Explain in one sentence *why* it survived now but did not in a plain Deployment.
3. Name the object that provides the durable disk, the object the pod uses to request it, and the object that provisions it.

**Challenge B — the StatefulSet shape**
1. State three concrete differences between a Deployment and a StatefulSet.
2. In `postgres-statefulset.yaml`, name the field that gives each pod its own PVC, the field that makes the Service headless, and the field that links the StatefulSet to that Service.
3. What is the exact name of the PVC created for the single pod, and what two things is that name built from?

**Challenge C — one-off work**
1. Run a migration as a Job that creates a `migrations` table and inserts a row. Name the field that stops the container from restarting in place and the field that caps retries.
2. Confirm the Job completed and read its logs. Then confirm the schema persisted in the database.
3. Explain why rolling the *app* back to an earlier version would not remove this migration, and name the migration pattern teams use to stay safe.

**Bonus question (mental model):** You `kubectl delete statefulset postgres` and immediately `kubectl get pvc`. The PVC `pgdata-postgres-0` is still there. You then re-apply the StatefulSet. Explain what happens to the data, why Kubernetes deliberately keeps the PVC when the StatefulSet is deleted, and what single additional command would be required to *actually* destroy the data.

---

*End of Module 6. Next: Module 7 — Health & Self-Healing: Probes, where we teach Kubernetes to tell "running" from "actually working" — liveness, readiness, and startup probes — so broken pods get restarted and traffic is withheld from pods that aren't ready, using the app's `/healthz` route we've been carrying since Module 2.*
