# Module 1 — Cluster Recon & Your First Pod

> **Hands-on rule:** type every command. This course is a *project* — we build a real web app (a small API backed by Redis + Postgres) on Kubernetes, one primitive at a time, until it's production-shaped. Module 1 is the ground floor: get oriented in the cluster, then run the smallest possible unit of work — a single pod — and learn to interrogate it when it misbehaves.
>
> **Environment:** macOS + Docker Desktop with Kubernetes enabled (single-node). Where the Mac changes things, it's called out.
>
> **What this module is *not*:** a Kubernetes theory lecture. We explain just enough *what* and *why* to make each command meaningful, then we run a lot of commands. Depth comes later, exactly where the project needs it.

---

## Chunk 1 — What Kubernetes is, in one breath

You already know Docker: an image is a frozen template, a container is a live process stamped from it. That works great on one machine. The moment you have *many* containers across *many* machines that need to find each other, restart when they die, scale under load, and roll out new versions without downtime — you need an orchestrator. That's Kubernetes (K8s).

**The mental model that powers this whole course:**

> You don't tell Kubernetes *how* to run things step by step. You declare *what you want* — "I want 3 copies of this app, always" — and Kubernetes works continuously to make reality match that declaration. This is the **declarative model**, and it's the single most important idea here. Every YAML file you write is a statement of desired state. The cluster's job is to close the gap between desired and actual, forever.

If a pod dies, you didn't ask for a dead pod — you asked for 3 running ones — so Kubernetes makes a new one. You'll *see* this self-healing happen in Module 2, and it'll feel like magic until it's just Tuesday.

**The vocabulary you need today (the rest arrives when the project needs it):**

- **Node** — a machine (VM or physical) that runs your workloads. Docker Desktop gives you exactly one node that's both the control plane and the worker.
- **Pod** — the smallest thing Kubernetes runs. A pod wraps **one or more containers** that share a network address and storage. 99% of the time it's one container per pod; we'll meet the multi-container case (init containers, sidecars) in Module 5.
- **Control plane** — the brain: the API server you talk to, the scheduler that places pods on nodes, and the controllers that watch desired-vs-actual and act.

That's enough theory. Open a terminal.

---

## Chunk 2 — Is the cluster even alive?

Everything in Kubernetes is a conversation with the **API server** via the `kubectl` CLI. Before anything else, confirm `kubectl` is pointed at your Docker Desktop cluster and the cluster is answering.

```bash
kubectl version
```

Expect a client version and a server version. The server block proves the API server is reachable:

```
Client Version: v1.30.x
Kustomize Version: v5.x.x
Server Version: v1.30.x
```

If you see `couldn't connect to a server` or a timeout, Kubernetes isn't running — open Docker Desktop → Settings → Kubernetes → ensure **Enable Kubernetes** is checked, wait for the status dot to go green, retry.

Now — *which* cluster are you talking to? `kubectl` can be configured for many clusters; the active one is the **current context**. Burn this in early, because pointing commands at the wrong cluster is a classic disaster.

```bash
kubectl config current-context
```

```
docker-desktop
```

If it says anything else (`minikube`, a cloud cluster name), switch:

```bash
kubectl config get-contexts          # list all contexts; * marks the active one
kubectl config use-context docker-desktop
```

Now look at the node:

```bash
kubectl get nodes
```

```
NAME             STATUS   ROLES           AGE   VERSION
docker-desktop   Ready    control-plane   10d   v1.30.x
```

`STATUS: Ready` is what you want. One node, wearing the `control-plane` role *and* (invisibly) running your workloads — that single-node compression is exactly why Docker Desktop is the simplest place to learn.

Want more detail about that node? Same verb-noun pattern, with `-o wide`:

```bash
kubectl get nodes -o wide
```

```
NAME             STATUS   ROLES           AGE   VERSION   INTERNAL-IP   ...   OS-IMAGE                KERNEL-VERSION    CONTAINER-RUNTIME
docker-desktop   Ready    control-plane   10d   v1.30.x   192.168.65.3  ...   Docker Desktop          6.x.x             docker://27.x.x
```

Notice `CONTAINER-RUNTIME: docker://...` — under the orchestration, it's still containers all the way down. Kubernetes is the conductor; Docker (well, the container runtime) is the orchestra.

---

## Chunk 3 — The shape of every kubectl command

You'll type thousands of kubectl commands. Almost all follow one grammar:

```
kubectl <verb> <resource-type> [name] [flags]
```

- **verb** — `get`, `describe`, `create`, `apply`, `delete`, `logs`, `exec`, `edit`, `scale`…
- **resource-type** — `pods`, `nodes`, `deployments`, `services`, `configmaps`…
- **name** — optional; omit it to act on all of that type.
- **flags** — `-o wide`, `-n <namespace>`, `--watch`, etc.

Learn this rhythm and unfamiliar commands become guessable. Two universal helpers prove the point:

```bash
kubectl api-resources        # every resource type your cluster knows, with short names
```

Skim that output once. See the `SHORTNAMES` column? `pods` = `po`, `deployments` = `deploy`, `services` = `svc`, `namespaces` = `ns`. You'll use those constantly.

And the command that ends most "what fields go in this YAML?" searches:

```bash
kubectl explain pod                  # top-level pod fields, documented inline
kubectl explain pod.spec             # drill into the spec
kubectl explain pod.spec.containers  # drill further
```

`kubectl explain` is the offline manual. When we hit a complex resource later (probes, affinity, securityContext), this is how you discover the exact field path without leaving the terminal. File it away — it's an Audi ring we'll spin many times.

---

## Chunk 4 — Namespaces: your project's room in the house

A **namespace** is a virtual partition inside the cluster — a way to group related resources and keep them from colliding with everything else. The cluster ships with a few:

```bash
kubectl get namespaces
```

```
NAME              STATUS   AGE
default           Active   10d
kube-system       Active   10d
kube-node-lease   Active   10d
kube-public       Active   10d
```

`kube-system` holds Kubernetes' own machinery (the DNS server, the API proxy). `default` is where your commands land if you don't specify otherwise — and dumping a whole project in `default` is how clusters become swamps.

So, mirroring the Docker course's `demo` discipline, we give this project its own room. Create it imperatively:

```bash
kubectl create namespace webapp
```

```
namespace/webapp created
```

**Predict before you run:** what does this print?

```bash
kubectl get ns
```

You should now see `webapp` in the list with `STATUS: Active`. (And yes — `ns` worked because of that shortname column from Chunk 3.)

Typing `-n webapp` on every single command for 13 modules would be torture. Pin the namespace into your current context so it becomes the default:

```bash
kubectl config set-context --current --namespace=webapp
```

```
Context "docker-desktop" modified.
```

Verify it stuck:

```bash
kubectl config view --minify | grep namespace:
```

```
    namespace: webapp
```

From here on, bare `kubectl get pods` means "pods in `webapp`." When we need to peek at another namespace, we'll be explicit with `-n kube-system`. Prove the default works — this should be empty (no pods yet):

```bash
kubectl get pods
```

```
No resources found in webapp namespace.
```

That "No resources found" message is your friend: it confirms both the namespace default *and* that you're starting clean.

---

## Chunk 5 — Your first pod, the imperative way

Time to run something. We'll use a public image you don't have to build — `nginx` — purely to learn pod mechanics. The *real* application image arrives in Module 2 once we know how pods behave.

The fastest way to get a pod running:

```bash
kubectl run web --image=nginx:1.27-alpine
```

```
pod/web created
```

`kubectl run <name> --image=<img>` is the pod equivalent of `docker run`. Now watch it come to life:

```bash
kubectl get pods
```

You might catch it mid-startup:

```
NAME   READY   STATUS              RESTARTS   AGE
web    0/1     ContainerCreating   0          3s
```

`ContainerCreating` means Kubernetes is pulling the image and setting up the pod. Run it again a few seconds later:

```bash
kubectl get pods
```

```
NAME   READY   STATUS    RESTARTS   AGE
web    1/1     Running   0          15s
```

Decode that line — every column earns its keep:
- **READY `1/1`** — 1 of 1 containers in the pod are ready. (Multi-container pods show `2/2`, etc.)
- **STATUS `Running`** — the pod's phase.
- **RESTARTS `0`** — how many times a container has crashed and been restarted. Non-zero here is a smell we'll chase in Chunk 9.
- **AGE** — how long since creation.

Rather than re-running `get` over and over, watch it live — same trick as `docker logs -f`, different flag:

```bash
kubectl get pods --watch
```

The table refreshes in place as state changes. `Ctrl+C` to stop watching (the pod keeps running — watching is read-only, just like detaching from Docker logs).

Want richer columns without `describe`?

```bash
kubectl get pods -o wide
```

```
NAME   READY   STATUS    RESTARTS   AGE   IP           NODE             NOMINATED NODE   READINESS GATES
web    1/1     Running   0          90s   10.1.0.12    docker-desktop   <none>           <none>
```

That **IP** column is the pod's own cluster-internal address. Note it's a `10.x` address, not `localhost` — pods get their own IPs. You can't reach it from your Mac's browser yet; that's what Services solve in Module 3. Forward reference planted.

---

## Chunk 6 — `describe`: the single most useful debugging verb

`get` gives you the one-line status. When you need the *full story* of a resource — its config, its current state, and crucially the **timeline of events** — you `describe` it.

```bash
kubectl describe pod web
```

A wall of output. You don't read it top to bottom; you learn where to *look*. The structure, top to bottom:

```
Name:             web
Namespace:        webapp
Node:             docker-desktop/192.168.65.3
Start Time:       ...
Labels:           run=web
Annotations:      <none>
Status:           Running
IP:               10.1.0.12
Containers:
  web:
    Image:          nginx:1.27-alpine
    Port:           <none>
    State:          Running
    Ready:          True
    Restart Count:  0
...
Events:
  Type    Reason     Age   From               Message
  ----    ------     ----  ----               -------
  Normal  Scheduled  2m    default-scheduler  Successfully assigned webapp/web to docker-desktop
  Normal  Pulling    2m    kubelet            Pulling image "nginx:1.27-alpine"
  Normal  Pulled     2m    kubelet            Successfully pulled image
  Normal  Created    2m    kubelet            Created container web
  Normal  Started    2m    kubelet            Started container web
```

**The single most important section is `Events:` at the bottom.** It's a chronological log of everything Kubernetes did to this pod — scheduled it, pulled the image, created and started the container. When a pod *won't* start, this is the first place you look, every time. We'll deliberately break a pod in Chunk 9 and read the failure right here.

The `Labels: run=web` line is worth noticing too — `kubectl run` auto-tagged the pod. Labels are how Kubernetes groups and selects resources; they become load-bearing in Module 2 (how a Deployment finds its pods) and Module 3 (how a Service finds its targets). Another ring, introduced quietly now.

---

## Chunk 7 — Logs and exec: the Docker reflexes still work

A pod's logs are whatever its container wrote to stdout/stderr — identical concept to Docker. Same muscle memory, kubectl spelling:

```bash
kubectl logs web                  # all logs so far
kubectl logs --tail=5 web         # last 5 lines
kubectl logs -f web               # follow live (Ctrl+C to stop following)
kubectl logs --since=5m web       # last 5 minutes
kubectl logs --timestamps web     # prefix each line with a timestamp
```

With `-f` running, you'll see nginx log lines appear as it handles requests (we'll generate some by exec-ing in). `Ctrl+C` detaches from the stream — **the pod keeps running**, exactly like `docker logs -f`.

And stepping inside a running pod — the `docker exec` reflex, respelled. Note the `--` separator: everything after it is the command to run *inside* the container.

```bash
kubectl exec -it web -- sh
```

Your prompt changes; you're inside:

```
/ #
```

Prove where you are, then generate a log line and leave:

```bash
cat /etc/os-release            # Alpine, inside the pod
ls /usr/share/nginx/html       # nginx's web root
wget -qO- localhost            # hit nginx from inside; produces a log line
exit
```

Now check the logs again — your in-pod request shows up:

```bash
kubectl logs --tail=3 web
```

```
127.0.0.1 - - [..] "GET / HTTP/1.1" 200 615 "-" "Wget" "-"
```

**Burn in the distinction, same as Docker:** `kubectl run` creates a *new* pod; `kubectl exec` enters one that's *already running*. One-off commands work without a shell, too:

```bash
kubectl exec web -- nginx -v
kubectl exec web -- cat /etc/nginx/nginx.conf
```

---

## Chunk 8 — The same pod, declared in YAML

Imperative `kubectl run` is great for throwaway experiments. But the whole point of Kubernetes is the **declarative model** from Chunk 1 — you describe desired state in a file, commit it to git, and apply it. Every real thing in this project lives in YAML. So let's express that exact same pod as a manifest.

First, a beautiful trick: don't write YAML from scratch — have Kubernetes generate it. `--dry-run=client` builds the object *without* sending it to the cluster, and `-o yaml` prints it:

```bash
kubectl run web2 --image=nginx:1.27-alpine --dry-run=client -o yaml
```

```yaml
apiVersion: v1
kind: Pod
metadata:
  creationTimestamp: null
  labels:
    run: web2
  name: web2
spec:
  containers:
  - image: nginx:1.27-alpine
    name: web2
    resources: {}
  dnsPolicy: ClusterFirst
  restartPolicy: Always
status: {}
```

That's the skeleton. Let's write a clean, hand-tailored version. Create a file called `pod.yaml` with this **complete** content:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: web
  namespace: webapp
  labels:
    app: web
    tier: frontend
spec:
  containers:
    - name: web
      image: nginx:1.27-alpine
      ports:
        - containerPort: 80
```

Read it as four answers to four questions:
- **`apiVersion` / `kind`** — *what kind of object is this?* A core-v1 `Pod`.
- **`metadata`** — *what do we call it and how is it tagged?* Name `web`, in namespace `webapp`, with labels `app=web` and `tier=frontend`. (Those labels are deliberate — Module 3's Service will hunt for `app: web`.)
- **`spec`** — *what should it actually run?* One container named `web`, the nginx image, declaring it listens on port 80.

The `web` pod from Chunk 5 is still running, though, and names are unique within a namespace. Before we `apply`, remove the imperative one:

```bash
kubectl delete pod web
```

```
pod "web" deleted
```

Now apply the manifest. `apply` is the declarative verb you'll use for the rest of the course — it means "make the cluster match this file":

```bash
kubectl apply -f pod.yaml
```

```
pod/web created
```

**Predict before you run** — what STATUS, and what does the `-o wide` IP look like?

```bash
kubectl get pods -o wide
```

```
NAME   READY   STATUS    RESTARTS   AGE   IP          NODE             ...
web    1/1     Running   0          12s   10.1.0.13   docker-desktop   ...
```

Same running pod — but now it's *reproducible*. Anyone with this file gets the identical pod. That's the difference between `kubectl run` (a verbal instruction, gone once spoken) and `kubectl apply -f` (a durable, version-controllable declaration).

The real superpower of `apply`: run it **again**.

```bash
kubectl apply -f pod.yaml
```

```
pod/web unchanged
```

`unchanged` — Kubernetes compared your file to reality, found no difference, and did nothing. `apply` is *idempotent*: applying the same desired state repeatedly is safe. This is the declarative model working for you, and it's why `apply` beats imperative commands for anything that matters.

---

## Chunk 9 — Manufactured failure: a pod that won't start

You learn debugging by debugging. Let's break a pod *on purpose* and read the wreckage, because in real life pods fail constantly and `describe` + `logs` are how you survive.

Create `broken.yaml` with a typo'd image tag — a version that doesn't exist:

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: broken
  namespace: webapp
  labels:
    app: broken
spec:
  containers:
    - name: broken
      image: nginx:1.27-albine
```

(`albine`, not `alpine` — a fat-finger that happens constantly.)

```bash
kubectl apply -f broken.yaml
```

```
pod/broken created
```

It *accepted* the manifest — the YAML is valid, the image just doesn't exist. **Predict:** what STATUS will this pod show? Check:

```bash
kubectl get pods
```

```
NAME     READY   STATUS         RESTARTS   AGE
broken   0/1     ErrImagePull   0          8s
web      1/1     Running        0          5m
```

`ErrImagePull` — and if you wait and re-check, it becomes `ImagePullBackOff` (Kubernetes backing off and retrying with increasing delay). Now do what you'll do every time: `describe` it and read the bottom.

```bash
kubectl describe pod broken
```

Scroll to `Events:`:

```
Events:
  Type     Reason     Age                From               Message
  ----     ------     ----               ----               -------
  Normal   Scheduled  20s                default-scheduler  Successfully assigned webapp/broken to docker-desktop
  Normal   Pulling    19s                kubelet            Pulling image "nginx:1.27-albine"
  Warning  Failed     17s                kubelet            Failed to pull image "nginx:1.27-albine": ... not found
  Warning  Failed     17s                kubelet            Error: ErrImagePull
  Normal   BackOff    5s (x2 over 16s)   kubelet            Back-off pulling image "nginx:1.27-albine"
  Warning  Failed     5s (x2 over 16s)   kubelet            Error: ImagePullBackOff
```

There it is, in plain English: `Failed to pull image ... not found`. The events told you exactly what's wrong without guessing. **This reflex — pod not happy → `kubectl describe` → read `Events:` — is the most valuable habit in this entire course.** We'll trigger crash loops, failing probes, and scheduling rejections in later modules, and the diagnosis always starts here.

Note that `kubectl logs broken` would *not* help here — there are no logs, because the container never started. Logs are for containers that ran; `describe` events are for containers that won't. Knowing which tool fits which failure is the skill.

Clean up the broken one:

```bash
kubectl delete -f broken.yaml
```

```
pod "broken" deleted
```

---

## Chunk 10 — Deleting things, and the lifecycle truth

You can delete by name or by the file that created it — learn both:

```bash
kubectl delete pod web              # by type + name
kubectl delete -f pod.yaml          # by manifest (deletes what the file declares)
```

Delete the `web` pod now (either way), then prove the lifecycle truth that mirrors Docker's "containers are disposable":

```bash
kubectl delete pod web
kubectl get pods
```

```
pod "web" deleted
No resources found in webapp namespace.
```

Gone — and unlike Docker, there's no `-a` flag showing a stopped-but-existing pod. When you delete a bare pod, **it's gone, with nothing to restart it.** Nobody declared "there should always be a `web` pod," so nothing recreates it.

That sentence is the entire motivation for Module 2. A bare pod is fragile: delete it, or let it crash hard enough, and it stays dead. Real systems need something watching that says "I was promised one of these — make another." That something is a **Deployment**, and meeting it is exactly where we go next.

One more deletion nuance worth knowing now — when you delete, Kubernetes asks the pod to shut down *gracefully* (a termination grace period, default 30s) before forcing it. Usually invisible. If a pod is wedged and won't terminate, force it:

```bash
kubectl delete pod web --grace-period=0 --force
```

Use that sparingly — same spirit as `docker kill` vs `docker stop`.

---

## Chunk 11 — Command cheat sheet

| Goal | Command |
|---|---|
| Client + server versions | `kubectl version` |
| Which cluster am I on? | `kubectl config current-context` |
| List / switch contexts | `kubectl config get-contexts` / `kubectl config use-context <ctx>` |
| List nodes (wide) | `kubectl get nodes -o wide` |
| Every resource type + shortnames | `kubectl api-resources` |
| Field docs for a resource | `kubectl explain pod.spec.containers` |
| List namespaces | `kubectl get ns` |
| Create a namespace | `kubectl create namespace <n>` |
| Set default namespace | `kubectl config set-context --current --namespace=<n>` |
| Run a pod (imperative) | `kubectl run <n> --image=<img>` |
| List pods (wide / watch) | `kubectl get pods -o wide` / `kubectl get pods --watch` |
| Full detail + event timeline | `kubectl describe pod <n>` |
| Read logs (tail / follow / since) | `kubectl logs --tail=20 -f --since=10m <n>` |
| Shell into a running pod | `kubectl exec -it <n> -- sh` |
| One-off command in a pod | `kubectl exec <n> -- <cmd>` |
| Generate YAML without applying | `kubectl run <n> --image=<img> --dry-run=client -o yaml` |
| Apply a manifest (declarative) | `kubectl apply -f <file>` |
| Delete by name / by file | `kubectl delete pod <n>` / `kubectl delete -f <file>` |
| Force-delete a wedged pod | `kubectl delete pod <n> --grace-period=0 --force` |

---

## Chunk 12 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — recon & first pod**
1. Confirm your current context is `docker-desktop` and your default namespace is `webapp`.
2. Run a pod named `probe` from `nginx:1.27-alpine` imperatively.
3. In one command, see its status *and* its pod IP and node.
4. Exec in, run `wget -qO- localhost`, then exit.
5. Read just the last 3 log lines to confirm your request was logged.
6. Describe the pod and name the section you'd read first if it had failed to start.
7. Delete it.

**Challenge B — declarative & debugging**
1. Without writing YAML by hand, generate a manifest for a pod named `gen` (`nginx:1.27-alpine`) and save it to `gen.yaml`.
2. Edit `gen.yaml` to add the labels `app: gen` and `tier: test`, then `apply` it.
3. Run `apply` a second time — predict the output before you press enter.
4. Now corrupt the image tag to something nonexistent and `apply` again. What STATUS appears? Which command reveals *why*, and which section of its output names the cause?
5. Explain in one sentence why `kubectl logs gen` is useless for this particular failure.
6. Clean up everything in the namespace.

**Bonus question (mental model):** You delete the `web` pod and nothing recreates it — yet later in this course, deleting a pod will cause an *identical replacement* to appear within seconds. What's the difference between those two situations, and what is the name of the thing that will be doing the recreating? Answer in terms of *desired state vs actual state*.

---

*End of Module 1. Next: Module 2 — Pods Aren't Enough: ReplicaSets → Deployments, where we deploy the real application, watch Kubernetes resurrect pods we kill, and roll out a new version without downtime.*
