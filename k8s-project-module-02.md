# Module 2 — Pods Aren't Enough: ReplicaSets → Deployments

> **Hands-on rule:** type every command. Module 1 left us with a hard truth: delete a bare pod and it stays dead — nobody promised the cluster it should exist. This module fixes that. We build the *real* application image, hand it to a **Deployment**, and watch Kubernetes resurrect pods we deliberately murder, scale on command, and roll out a new version with zero downtime — then roll it back.
>
> **Environment:** macOS + Docker Desktop with Kubernetes enabled (single-node). Default namespace `webapp` (set in Module 1). If you skipped M1: `kubectl config set-context --current --namespace=webapp` after creating the namespace.
>
> **New this module:** the `webapp-api` image (built here, not borrowed), ReplicaSets, Deployments, `scale`, rollouts, rollback, and the label-selector machinery that stitches them together.

---

## Chunk 1 — Why a bare pod is a liability

Recall the end of Module 1: you deleted the `web` pod and `kubectl get pods` said *No resources found*. Nothing brought it back. In production that's a disaster — a node reboots, a pod OOMs, someone fat-fingers a `delete`, and your app is simply gone until a human notices.

Kubernetes' answer is a **controller**: a control-plane loop that watches *desired state* against *actual state* and acts to close the gap. You declare "I want 3 of these pods, always," and the controller becomes a tireless night-shift worker — a pod dies, it makes another; you ask for more, it scales up; you push a new version, it replaces them in a controlled march.

Two controllers matter here, and they're layered:

- **ReplicaSet** — the primitive. Its one job: *keep exactly N copies of a pod running.* That's it. It has no concept of "new version."
- **Deployment** — wraps ReplicaSets to add **versioned rollouts and rollback**. When you change the image, the Deployment creates a *new* ReplicaSet and shifts pods from old to new gradually.

> **Mental model:** You almost never create a ReplicaSet directly. You create a **Deployment**, and it manages ReplicaSets *for* you — one per version. The Deployment is the steering wheel; the ReplicaSet is the axle. We'll build a raw ReplicaSet once, purely to see the axle, then never again.

---

## Chunk 2 — Build the real application image

Time to stop borrowing nginx. We'll build a tiny web API — a Flask app, but the *image* is named `webapp-api` so it can never collide with anything from earlier courses. It just reports its own hostname (the pod name), which makes load-balancing and rollouts visible later.

Make a working directory and drop in three files.

`app.py`:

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

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
```

`requirements.txt`:

```
flask==3.0.3
```

`Dockerfile`:

```dockerfile
FROM python:3.12-alpine
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
ENV APP_VERSION=1.0
EXPOSE 5000
CMD ["python", "app.py"]
```

Build it. **On Docker Desktop, images you build are automatically visible to the Kubernetes cluster** — there's no registry hop, because the cluster shares Docker Desktop's image store. That's a Docker-Desktop convenience you should *not* assume on real clusters (there you'd push to a registry). We'll flag that seam explicitly.

```bash
docker build -t webapp-api:1.0 .
```

```
[+] Building 12.4s (10/10) FINISHED
 => naming to docker.io/library/webapp-api:1.0
```

Confirm it exists and give it a quick local smoke test before Kubernetes ever touches it — always prove the image works *outside* the cluster first, so that if the pod misbehaves you know it's Kubernetes, not the app:

```bash
docker images webapp-api
docker run --rm -p 5000:5000 -d --name smoke webapp-api:1.0
curl localhost:5000
docker rm -f smoke
```

```
{"message":"webapp-api is alive","pod":"<container-id>","version":"1.0"}
```

Image works. Now hand it to Kubernetes.

> **Real-cluster seam:** if you were on a remote cluster, right here you'd `docker tag webapp-api:1.0 <registry>/webapp-api:1.0 && docker push ...`, and your manifests would reference the registry path. On Docker Desktop we skip that. Everything else in this course is identical to a real cluster.

---

## Chunk 3 — The axle: a raw ReplicaSet (once)

Before the Deployment, let's see the ReplicaSet naked — just once — so its behavior isn't magic later.

Create `replicaset.yaml`:

```yaml
apiVersion: apps/v1
kind: ReplicaSet
metadata:
  name: webapp-rs
  namespace: webapp
  labels:
    app: webapp
spec:
  replicas: 3
  selector:
    matchLabels:
      app: webapp
  template:
    metadata:
      labels:
        app: webapp
    spec:
      containers:
        - name: webapp-api
          image: webapp-api:1.0
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
```

Three parts do all the work, and this shape repeats in *every* controller for the rest of the course — learn it once:

- **`replicas: 3`** — desired state. "Keep three."
- **`selector.matchLabels`** — how the ReplicaSet *finds* the pods it owns: any pod labeled `app: webapp`.
- **`template`** — the cookie-cutter for pods it creates. Its labels **must match the selector**, or the ReplicaSet makes pods it then can't recognize (a classic self-inflicted wound we'll trigger deliberately).

Note `imagePullPolicy: IfNotPresent` — it tells Kubernetes "use the local image if you have it, don't try to pull from a registry." On Docker Desktop with a locally built image, this matters: the default policy for some tags is `Always`, which would try (and fail) to pull `webapp-api:1.0` from Docker Hub.

Apply and watch:

```bash
kubectl apply -f replicaset.yaml
kubectl get rs
```

```
NAME        DESIRED   CURRENT   READY   AGE
webapp-rs   3         3         3       8s
```

```bash
kubectl get pods
```

```
NAME              READY   STATUS    RESTARTS   AGE
webapp-rs-7x2k9   1/1     Running   0          12s
webapp-rs-b4m8p   1/1     Running   0          12s
webapp-rs-qz5w3   1/1     Running   0          12s
```

Three pods, names auto-suffixed from the ReplicaSet. Now the payoff — **kill one and watch it come back**:

```bash
kubectl delete pod webapp-rs-7x2k9
kubectl get pods
```

```
NAME              READY   STATUS              RESTARTS   AGE
webapp-rs-9nk2l   0/1     ContainerCreating   0          2s
webapp-rs-b4m8p   1/1     Running             0          90s
webapp-rs-qz5w3   1/1     Running             0          90s
```

A *brand new* pod (`-9nk2l`) is already being created. You asked for three; you deleted one; the controller noticed actual (2) ≠ desired (3) and acted within a second. **This is the self-healing you were promised in Module 1.** Watch it settle:

```bash
kubectl get pods --watch
```

You'll see `ContainerCreating → Running`. `Ctrl+C` when it's `1/1`.

Now delete the ReplicaSet — and note the cascade:

```bash
kubectl delete rs webapp-rs
kubectl get pods
```

```
No resources found in webapp namespace.
```

Deleting the ReplicaSet deleted all three pods it owned. Controllers *own* their pods (via a mechanism called owner references); delete the owner, the children go too. Good. We've seen the axle — now we drive the car.

---

## Chunk 4 — The real thing: a Deployment

Create `deployment.yaml`. It looks almost identical to the ReplicaSet — because a Deployment *is* a ReplicaSet manager wearing the same shape:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: webapp
  namespace: webapp
  labels:
    app: webapp
spec:
  replicas: 3
  selector:
    matchLabels:
      app: webapp
  template:
    metadata:
      labels:
        app: webapp
    spec:
      containers:
        - name: webapp-api
          image: webapp-api:1.0
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
```

Apply it, then look at what got created — this is the reveal:

```bash
kubectl apply -f deployment.yaml
kubectl get deploy,rs,pods
```

```
NAME                     READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/webapp   3/3     3            3           10s

NAME                                DESIRED   CURRENT   READY   AGE
replicaset.apps/webapp-6d4f8c9b7    3         3         3       10s

NAME                          READY   STATUS    RESTARTS   AGE
pod/webapp-6d4f8c9b7-4tzlq    1/1     Running   0          10s
pod/webapp-6d4f8c9b7-8xw6r    1/1     Running   0          10s
pod/webapp-6d4f8c9b7-mp2nd    1/1     Running   0          10s
```

**Read the ownership chain top to bottom:** you created *one* Deployment. It created *one* ReplicaSet (`webapp-6d4f8c9b7` — that hash suffix identifies this version). The ReplicaSet created *three* pods (each named `<rs-name>-<random>`). You never mentioned the ReplicaSet — the Deployment made it. That's the layering from Chunk 1, made concrete.

The Deployment's own status view:

```bash
kubectl get deployment webapp -o wide
```

```
NAME     READY   UP-TO-DATE   AVAILABLE   AGE   CONTAINERS    IMAGES           SELECTOR
webapp   3/3     3            3           2m    webapp-api    webapp-api:1.0   app=webapp
```

- **READY 3/3** — 3 desired, 3 ready.
- **UP-TO-DATE** — pods running the latest template.
- **AVAILABLE** — pods that have been ready long enough to serve.

Self-healing works here too, one layer removed — delete a pod, the ReplicaSet (managed by the Deployment) replaces it:

```bash
kubectl delete pod -l app=webapp --field-selector status.phase=Running | head -1
kubectl get pods
```

(The `-l app=webapp` is a **label selector** — "act on pods with this label." Selectors are everywhere from now on.)

---

## Chunk 5 — Scaling: two ways

You want more copies. Imperative first, because it's instant and you'll use it constantly in real ops:

```bash
kubectl scale deployment webapp --replicas=5
kubectl get pods
```

```
NAME                       READY   STATUS              RESTARTS   AGE
webapp-6d4f8c9b7-4tzlq     1/1     Running             0          5m
webapp-6d4f8c9b7-8xw6r     1/1     Running             0          5m
webapp-6d4f8c9b7-mp2nd     1/1     Running             0          5m
webapp-6d4f8c9b7-r7k4x     0/1     ContainerCreating   0          2s
webapp-6d4f8c9b7-tn9wq     0/1     ContainerCreating   0          2s
```

Two new pods spinning up to reach 5. Scale back down:

```bash
kubectl scale deployment webapp --replicas=2
kubectl get pods
```

You'll see three pods enter `Terminating`. Kubernetes picks which to remove and drains them gracefully.

**The catch with imperative scaling:** your `deployment.yaml` still says `replicas: 3`. The file and reality now disagree. If you re-`apply` the file, it snaps back to 3. This is the declarative model asserting itself — and it's a real footgun. **Predict:** what happens here?

```bash
kubectl apply -f deployment.yaml
kubectl get deployment webapp
```

```
NAME     READY   UP-TO-DATE   AVAILABLE   AGE
webapp   3/3     3            3           8m
```

Back to 3 — the file won. Lesson: for anything durable, change the *file* and re-apply; use `kubectl scale` only for quick, temporary adjustments you're fine losing. (In Module 9, the HPA will scale automatically, and we'll deal with the file-vs-autoscaler tension there.)

---

## Chunk 6 — The main event: a rolling update

Here's what Deployments exist for. Your app is at v1.0. Let's ship v1.1 with **zero downtime** — old pods stay serving until new ones are ready.

First, build a genuinely different image so the change is visible. Edit `app.py`'s `ENV`? No — edit the Dockerfile's version and rebuild under a new tag:

```bash
docker build -t webapp-api:1.1 --build-arg dummy=1 .
```

Actually, make the version real. Change the last lines of your `Dockerfile` to:

```dockerfile
ENV APP_VERSION=1.1
EXPOSE 5000
CMD ["python", "app.py"]
```

Rebuild:

```bash
docker build -t webapp-api:1.1 .
docker images webapp-api
```

```
REPOSITORY    TAG   IMAGE ID       CREATED         SIZE
webapp-api    1.1   a1b2c3d4e5f6   5 seconds ago   58MB
webapp-api    1.0   f6e5d4c3b2a1   20 minutes ago  58MB
```

Now trigger the rollout. Update the image and immediately watch the rollout status in a second command:

```bash
kubectl set image deployment/webapp webapp-api=webapp-api:1.1
kubectl rollout status deployment/webapp
```

```
Waiting for deployment "webapp" rollout to finish: 1 out of 3 new replicas have been updated...
Waiting for deployment "webapp" rollout to finish: 2 out of 3 new replicas have been updated...
Waiting for deployment "webapp" rollout to finish: 1 old replicas are pending termination...
deployment "webapp" successfully rolled out
```

Look at what happened to the ReplicaSets:

```bash
kubectl get rs
```

```
NAME                DESIRED   CURRENT   READY   AGE
webapp-6d4f8c9b7    0         0         0       15m   # the v1.0 ReplicaSet, scaled to zero
webapp-5c8b9f6d4    3         3         3       40s   # the v1.1 ReplicaSet, now serving
```

**This is the whole mechanism in one view.** The Deployment didn't mutate the old pods — it created a *second* ReplicaSet for v1.1, scaled it up while scaling the v1.0 one down, pod by pod, keeping the total available. The old ReplicaSet is kept at 0 (not deleted) precisely so you can roll *back* to it.

> **`set image` vs editing the file:** `kubectl set image` is the fast imperative path (great for demos and hotfixes) but, like `scale`, it leaves your YAML stale. In real GitOps you'd bump the tag *in* `deployment.yaml` and `apply`. We use `set image` here to see the mechanics; remember the file now says `1.0` while reality says `1.1`.

Confirm the new version is actually serving. Exec into any pod and hit it:

```bash
kubectl exec deploy/webapp -- wget -qO- localhost:5000
```

```
{"message":"webapp-api is alive","pod":"webapp-5c8b9f6d4-xxxxx","version":"1.1"}
```

`version: 1.1`. Shipped.

---

## Chunk 7 — Rollout history and rollback

Every rollout is recorded. See the ledger:

```bash
kubectl rollout history deployment/webapp
```

```
deployment.apps/webapp
REVISION  CHANGE-CAUSE
1         <none>
2         <none>
```

`CHANGE-CAUSE` is `<none>` because we didn't annotate. You *can* record a reason:

```bash
kubectl annotate deployment/webapp kubernetes.io/change-cause="upgrade to 1.1"
```

Now the rollback — imagine v1.1 is broken in production and you need v1.0 back *now*:

```bash
kubectl rollout undo deployment/webapp
kubectl rollout status deployment/webapp
```

```
deployment "webapp" successfully rolled out
```

```bash
kubectl exec deploy/webapp -- wget -qO- localhost:5000
```

```
{"message":"webapp-api is alive","pod":"webapp-6d4f8c9b7-yyyyy","version":"1.0"}
```

Back to `1.0` — and *fast*, because the old ReplicaSet was still there at 0 replicas, ready to scale back up. That's why the Deployment keeps old ReplicaSets around. To jump to a *specific* revision instead of just the previous one:

```bash
kubectl rollout undo deployment/webapp --to-revision=2
```

> **Rollback scope — remember this:** a rollback reverts the *pods* (the application version). It does **not** revert database schema, migrations, or data. If v1.1 ran a migration, rolling the pods back to v1.0 leaves you with new-schema data and old-code pods — a mismatch. Application rollback ≠ data rollback. We'll confront stateful concerns head-on in Module 6.

---

## Chunk 8 — Manufactured failure #1: the selector/template mismatch

The most confusing self-inflicted Deployment wound: labels in the pod `template` that don't match the `selector`. Let's cause it and read the rejection.

Create `mismatch.yaml`:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: mismatch
  namespace: webapp
spec:
  replicas: 2
  selector:
    matchLabels:
      app: mismatch
  template:
    metadata:
      labels:
        app: WRONG        # <-- does not match the selector above
    spec:
      containers:
        - name: webapp-api
          image: webapp-api:1.0
          imagePullPolicy: IfNotPresent
```

**Predict:** does this apply cleanly, fail at apply time, or apply-but-never-work?

```bash
kubectl apply -f mismatch.yaml
```

```
The Deployment "mismatch" is invalid: spec.template.metadata.labels: Invalid value:
map[string]string{"app":"WRONG"}: `selector` does not match template `labels`
```

Kubernetes catches this one at **admission time** — the API server refuses it outright. Good: a whole class of bug rejected before it exists. Fix the label to `app: mismatch`, re-apply, confirm it runs, then clean up:

```bash
kubectl delete -f mismatch.yaml --ignore-not-found
```

---

## Chunk 9 — Manufactured failure #2: the CrashLoopBackOff

Now a runtime failure — the one you'll meet most in real life. We deploy an image whose container starts and immediately dies. Kubernetes restarts it, it dies again, and you get the infamous `CrashLoopBackOff`.

Create `crasher.yaml` — same shape, but the container runs a command that exits instantly:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: crasher
  namespace: webapp
spec:
  replicas: 1
  selector:
    matchLabels:
      app: crasher
  template:
    metadata:
      labels:
        app: crasher
    spec:
      containers:
        - name: crasher
          image: webapp-api:1.0
          imagePullPolicy: IfNotPresent
          command: ["sh", "-c", "echo starting; sleep 2; exit 1"]
```

```bash
kubectl apply -f crasher.yaml
kubectl get pods -l app=crasher --watch
```

Watch the RESTARTS climb and the status cycle:

```
NAME                       READY   STATUS      RESTARTS   AGE
crasher-7d9c8b6f5-k2xqp    0/1     Running     0          2s
crasher-7d9c8b6f5-k2xqp    0/1     Error       1          4s
crasher-7d9c8b6f5-k2xqp    0/1     CrashLoopBackOff   1   6s
crasher-7d9c8b6f5-k2xqp    0/1     Running     2          20s
crasher-7d9c8b6f5-k2xqp    0/1     CrashLoopBackOff   2   24s
```

`Ctrl+C`. `CrashLoopBackOff` means: the container keeps exiting, and Kubernetes is deliberately *waiting longer between restarts* each time (exponential backoff — 10s, 20s, 40s…) so a broken app doesn't hammer the node. Now diagnose it the way you always will:

```bash
kubectl describe pod -l app=crasher | tail -20
```

Read the `Last State` and `Events`:

```
    Last State:     Terminated
      Reason:       Error
      Exit Code:    1
      ...
Events:
  ...
  Warning  BackOff  5s (x3 over 30s)  kubelet  Back-off restarting failed container crasher
```

`Exit Code: 1` — the container is *choosing* to fail. Unlike Module 1's `ImagePullBackOff`, here the container *did* start, so **logs are useful this time**:

```bash
kubectl logs -l app=crasher --tail=5
```

```
starting
```

The log shows `starting` then nothing — it printed and died, exactly matching our `sh -c "echo starting; sleep 2; exit 1"`. **The diagnostic split to internalize:** container never started (image/config problem) → read `describe` events; container started then died → read `logs` *and* the `Last State` exit code. Clean up:

```bash
kubectl delete -f crasher.yaml
```

---

## Chunk 10 — Reading the Deployment's own state

Two commands round out your Deployment fluency. First, the human-readable full picture:

```bash
kubectl describe deployment webapp
```

Scan for `Replicas:` (desired/updated/available), `StrategyType: RollingUpdate`, and the `RollingUpdateStrategy: 25% max unavailable, 25% max surge` line — that last one controls *how aggressively* rollouts swap pods, and we'll tune it in Module 13 for graceful production rollouts. Another ring planted.

Second, pause/resume — useful when you want to make *several* changes and roll them out as one batch instead of triggering a rollout per change:

```bash
kubectl rollout pause deployment/webapp
# ...make multiple changes: set image, set env, etc. — none roll out yet...
kubectl rollout resume deployment/webapp   # now everything rolls out together
```

Leave the `webapp` Deployment running at the end of this module — Module 3 needs it alive to put a Service in front of it. Confirm your clean end state:

```bash
kubectl get deploy,rs,pods
```

```
NAME                     READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/webapp   3/3     3            3           30m

NAME                                DESIRED   CURRENT   READY
replicaset.apps/webapp-6d4f8c9b7    3         3         3
replicaset.apps/webapp-5c8b9f6d4    0         0         0     # old revision, kept for rollback

NAME                          READY   STATUS    RESTARTS   AGE
pod/webapp-6d4f8c9b7-...       1/1     Running   0          5m
pod/webapp-6d4f8c9b7-...       1/1     Running   0          5m
pod/webapp-6d4f8c9b7-...       1/1     Running   0          5m
```

Three running pods on v1.0, one dormant ReplicaSet holding your rollback. That's a healthy Deployment.

---

## Chunk 11 — Command cheat sheet

| Goal | Command |
|---|---|
| Build the app image (Docker Desktop) | `docker build -t webapp-api:1.0 .` |
| Apply any manifest | `kubectl apply -f <file>` |
| See deploy + rs + pods together | `kubectl get deploy,rs,pods` |
| Deployment detail (strategy, events) | `kubectl describe deployment <n>` |
| Scale imperatively | `kubectl scale deployment <n> --replicas=<N>` |
| Change image (trigger rollout) | `kubectl set image deployment/<n> <container>=<img>:<tag>` |
| Watch a rollout | `kubectl rollout status deployment/<n>` |
| Rollout history | `kubectl rollout history deployment/<n>` |
| Record a change reason | `kubectl annotate deployment/<n> kubernetes.io/change-cause="..."` |
| Roll back (previous) | `kubectl rollout undo deployment/<n>` |
| Roll back to a revision | `kubectl rollout undo deployment/<n> --to-revision=<N>` |
| Pause / resume rollouts | `kubectl rollout pause\|resume deployment/<n>` |
| Act on pods by label | `kubectl delete pod -l app=<label>` |
| Exec into any deployment pod | `kubectl exec deploy/<n> -- <cmd>` |
| Logs across labeled pods | `kubectl logs -l app=<label> --tail=20` |

---

## Chunk 12 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — the self-healing loop**
1. From `deployment.yaml`, confirm the `webapp` Deployment is at 3/3.
2. List Deployment, ReplicaSet, and pods in a single command; identify which object owns which.
3. Delete one pod by label and, within one more command, prove a replacement appeared.
4. Scale to 4 imperatively, then explain in one sentence what re-applying `deployment.yaml` would do and why.

**Challenge B — rollout & rollback**
1. Build `webapp-api:1.2` (bump `APP_VERSION` in the Dockerfile).
2. Roll the Deployment to `1.2` and watch the rollout finish.
3. Prove the new version is serving by curling from inside a pod.
4. Inspect the ReplicaSets — how many, and what are their replica counts? Explain why the old one isn't deleted.
5. Roll back to the previous revision and confirm the version served.

**Challenge C — the debugging fork**
1. Deploy `crasher.yaml`. Identify the status and the RESTARTS behavior.
2. State which command (`describe` vs `logs`) tells you *why* — and why the *other* command was the right first move for Module 1's `ImagePullBackOff` but not here.
3. Clean up `crasher` and `mismatch`, leaving only `webapp` running.

**Bonus question (mental model):** A Deployment with `replicas: 3` is running v1.0. You run `kubectl set image ...:1.1`. For a few seconds, `kubectl get pods` shows *four or five* pods, not three. Explain why — using the words *ReplicaSet*, *max surge*, and *desired state* — and say where that surge behavior is configured.

---

*End of Module 2. Next: Module 3 — Talking to Your App: Services, where we give those three ephemeral, randomly-IP'd pods a single stable address, load-balance across them, and finally reach the app from your Mac's browser.*
