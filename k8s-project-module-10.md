# Module 10 — Scheduling Control *(deep-dive spike)*

> **Hands-on rule:** type every command. Until now you let Kubernetes decide *where* pods land. Usually that's fine. But real clusters need control: keep the database off cheap spot nodes, spread API replicas so one node failure doesn't take them all, pin GPU workloads to GPU machines. This deep-dive gives you the four levers for that control — **node selectors**, **node affinity**, **pod affinity/anti-affinity**, and **taints/tolerations** — the exact advanced area the last course only touched.
>
> **Environment:** macOS + Docker Desktop, single node `docker-desktop`, namespace `webapp`. Prereq: `webapp` Deployment (HPA-managed, min 2) from Module 9, `redis`, `postgres` StatefulSet.
>
> **The honest single-node caveat:** affinity and anti-affinity are about spreading pods *across nodes*, and we have exactly one node. So we do two things: (1) **label our single node** to make node-targeting rules real and observable, and (2) where a rule genuinely needs multiple nodes (like anti-affinity spreading), we **run it, read what the scheduler decides, and explain what would happen on a real multi-node cluster** — often by watching a pod sit `Pending` because its rule can't be satisfied. A `Pending` pod is not a failure here; it's the scheduler *proving the rule works*.
>
> **New this module:** `nodeSelector`, node labels, `nodeAffinity` (required vs preferred), `podAffinity`/`podAntiAffinity`, topology keys, taints, tolerations, and `cordon`/`drain`.

---

## Chunk 1 — How the scheduler decides, in one picture

When you create a pod, the **scheduler** picks a node in two phases:

1. **Filtering** — eliminate nodes the pod *can't* run on: not enough free requests (Module 8), a `nodeSelector` that doesn't match, a taint the pod doesn't tolerate. Hard yes/no.
2. **Scoring** — rank the surviving nodes and pick the best: spread, preferred affinities, least-loaded. Soft preferences.

Your scheduling levers plug into these two phases:

| Lever | Phase | Effect |
|---|---|---|
| `nodeSelector` | filter | pod runs *only* on nodes with matching labels |
| `nodeAffinity` (required) | filter | richer node-label matching, hard |
| `nodeAffinity` (preferred) | score | node-label matching, soft |
| `podAffinity`/`podAntiAffinity` | both | place near / away from *other pods* |
| taints + tolerations | filter | node *repels* pods unless they tolerate it |

> **Mental model:** node selectors and node affinity are the **pod choosing a node** ("I want to run on SSD nodes"). Taints and tolerations are the **node rejecting pods** ("nothing runs here unless it has a permit"). They're opposite directions of the same gate — pod-pull vs node-push — and they compose. Pod affinity/anti-affinity is a third thing: **pods choosing based on other pods**, not node attributes.

---

## Chunk 2 — See your node, then label it

Everything node-targeting keys off **node labels**. See what your node already has:

```bash
kubectl get nodes --show-labels
```

```
NAME             STATUS   ROLES           AGE   VERSION   LABELS
docker-desktop   Ready    control-plane   70d   v1.30.x   beta.kubernetes.io/arch=arm64,...,kubernetes.io/hostname=docker-desktop,node-role.kubernetes.io/control-plane=
```

Lots of built-in labels (arch, os, hostname). Now add your *own* labels to simulate the kind of node attributes a real cluster has — pretend this node is fast SSD storage in zone `a`:

```bash
kubectl label node docker-desktop disktype=ssd
kubectl label node docker-desktop topology.kubernetes.io/zone=zone-a
kubectl get node docker-desktop --show-labels | tr ',' '\n' | grep -E 'disktype|zone'
```

```
disktype=ssd
topology.kubernetes.io/zone=zone-a
```

These labels are now real targets. On a multi-node cluster you'd label different nodes differently (`disktype=ssd` on some, `disktype=hdd` on others); here we have one node wearing one set — enough to make targeting rules match or not-match observably.

---

## Chunk 3 — `nodeSelector`: the simplest targeting

`nodeSelector` is the blunt instrument: "only schedule on nodes with these exact labels." Add one to the app that requires SSD. Full pod spec (probes/resources retained, shown abbreviated):

```yaml
    spec:
      nodeSelector:
        disktype: ssd
      containers:
        - name: webapp-api
          image: webapp-api:1.3
          # ...envFrom, env, resources, probes as before...
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl get pods -l app=webapp -o wide
```

```
NAME              READY   STATUS    ...   NODE
webapp-...-aaaa   1/1     Running   ...   docker-desktop
webapp-...-bbbb   1/1     Running   ...   docker-desktop
```

Runs fine — our node *has* `disktype=ssd`. Now prove the *filter* by requiring a label the node lacks. Temporarily change it to `disktype: nvme`:

```yaml
      nodeSelector:
        disktype: nvme
```

**Predict:** what happens to the pods?

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp
```

```
NAME              READY   STATUS    RESTARTS   AGE
webapp-...-new    0/1     Pending   0          20s
```

`Pending` — and it stays there. The scheduler filtered out the only node (no `disktype=nvme`), leaving nowhere to place the pod. Read *why* directly:

```bash
kubectl describe pod -l app=webapp | grep -A3 Events | tail -4
```

```
Events:
  Warning  FailedScheduling  ...  default-scheduler  0/1 nodes are available: 1 node(s) didn't match
                                                       Pod's node affinity/selector. ...
```

`didn't match Pod's node affinity/selector` — the scheduler telling you plainly that no node satisfies the rule. **This `Pending` + `FailedScheduling` pair is the signature of an unsatisfiable placement rule**, and you'll see it for every hard scheduling constraint that can't be met. Revert to the label that matches:

```yaml
      nodeSelector:
        disktype: ssd
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

---

## Chunk 4 — Node affinity: `nodeSelector` with grammar

`nodeSelector` only does exact-match AND. **Node affinity** adds operators (`In`, `NotIn`, `Exists`, `Gt`, `Lt`), OR-groups, and crucially the **required vs preferred** distinction:

- **`requiredDuringSchedulingIgnoredDuringExecution`** — a *hard* rule (filter). Unsatisfiable → `Pending`, like `nodeSelector`.
- **`preferredDuringSchedulingIgnoredDuringExecution`** — a *soft* rule (score). Unsatisfiable → still schedules, just on a less-preferred node.

(The mouthful names describe *when* the rule applies: at scheduling time, yes; during execution, ignored — a pod already running isn't evicted if the node's labels later change.)

Replace `nodeSelector` with node affinity. Full pod spec fragment:

```yaml
    spec:
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
              - matchExpressions:
                  - key: disktype
                    operator: In
                    values: ["ssd", "nvme"]      # HARD: node must be ssd OR nvme
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              preference:
                matchExpressions:
                  - key: topology.kubernetes.io/zone
                    operator: In
                    values: ["zone-a"]           # SOFT: prefer zone-a, but don't require
      containers:
        - name: webapp-api
          image: webapp-api:1.3
          # ...rest unchanged...
```

Read it: *must* be on an `ssd` or `nvme` node (hard), and *prefer* `zone-a` (soft, weight 100). Our node satisfies both.

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl get pods -l app=webapp -o wide
```

```
NAME              READY   STATUS    ...   NODE
webapp-...-aaaa   1/1     Running   ...   docker-desktop
webapp-...-bbbb   1/1     Running   ...   docker-desktop
```

Both scheduled. The power of affinity over `nodeSelector`: the `In [ssd, nvme]` means "either type works," and the preferred block expresses "zone-a is better but zone-b is acceptable" — nuance `nodeSelector` simply can't express.

> **required vs preferred — the choice that matters:** use *required* only when the pod genuinely *cannot* run elsewhere (needs a GPU, must be in a compliance zone). Overusing required creates `Pending` pods the moment capacity is tight. Use *preferred* for "better if possible" — it degrades gracefully. A cluster full of required rules is a cluster that stops scheduling under pressure.

---

## Chunk 5 — Pod anti-affinity: spread the replicas (and the honest caveat)

This is the big one for resilience: **don't put all my API replicas on the same node**, so one node failure doesn't kill every replica at once. That's **podAntiAffinity** — "keep this pod away from other pods matching a label." Add it to the app. Full affinity block:

```yaml
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
              - matchExpressions:
                  - key: disktype
                    operator: In
                    values: ["ssd", "nvme"]
        podAntiAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            - labelSelector:
                matchLabels:
                  app: webapp
              topologyKey: kubernetes.io/hostname
```

The key parts:
- **`labelSelector: app: webapp`** — "avoid nodes that already run a pod labeled `app: webapp`" (i.e. other replicas of *this* app).
- **`topologyKey: kubernetes.io/hostname`** — the label defining the "domain" to spread across. `hostname` = per-node spread (one replica per node). Other topology keys spread per-zone, per-region, etc.
- `required` = hard: it *must* land on a node with no existing webapp pod.

**Now the honest single-node reality.** We have one node, and the rule says "no two webapp pods on the same node." **Predict** what happens to a 2-replica deployment.

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp -o wide
```

```
NAME              READY   STATUS    RESTARTS   AGE   NODE
webapp-...-aaaa   1/1     Running   0          30s   docker-desktop
webapp-...-bbbb   0/1     Pending   0          30s   <none>
```

**One runs, one is `Pending`** — and that `Pending` is the rule *working correctly*. The first replica took the only node; the second can't be placed anywhere without violating "one webapp per node," so the scheduler refuses. Confirm:

```bash
kubectl describe pod -l app=webapp | grep -A3 Events | tail -4
```

```
Events:
  Warning  FailedScheduling  ...  default-scheduler  0/1 nodes are available:
           1 node(s) didn't match pod anti-affinity rules. ...
```

`didn't match pod anti-affinity rules` — exactly the intended behavior with insufficient nodes.

> **What would happen on a real multi-node cluster:** with 3 worker nodes and this same rule, the 2 replicas would land on 2 *different* nodes, and a 4th replica would go `Pending` (only 3 nodes, can't place a 4th without doubling up). That's the resilience guarantee: a node dies, you lose at most one replica, never all of them. On our single node we can only *see the guarantee being enforced* (via the `Pending`), not the spread itself.

**The graceful alternative:** switch `required` to `preferred` anti-affinity — "spread if you can, but double up rather than leave pods `Pending`." That's usually the right choice for app replicas: you want spreading *and* you want all replicas running. Change it:

```yaml
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchLabels:
                    app: webapp
                topologyKey: kubernetes.io/hostname
```

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp -o wide
```

```
NAME              READY   STATUS    ...   NODE
webapp-...-aaaa   1/1     Running   ...   docker-desktop
webapp-...-bbbb   1/1     Running   ...   docker-desktop   # both run now (doubled up, since preferred)
```

Both `Running` — on the same node, because `preferred` allowed doubling up when spreading was impossible. On a multi-node cluster the same manifest would spread them first and only double up once nodes ran out. **This preferred-anti-affinity-on-hostname is the single most common real-world scheduling rule** — it's how you make a Deployment resilient to node failure without risking `Pending` replicas.

---

## Chunk 6 — Pod affinity: the opposite (co-location)

`podAffinity` is the mirror: place a pod *near* pods matching a label — useful when two components chat heavily and you want them on the same node/zone to cut latency. You'd rarely co-locate the stateless app (anti-affinity is better for it), but the shape is worth seeing. Conceptually, to keep a cache sidecar near the app you'd write:

```yaml
        podAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 50
              podAffinityTerm:
                labelSelector:
                  matchLabels:
                    app: webapp
                topologyKey: kubernetes.io/hostname
```

Same grammar as anti-affinity, opposite intent: `podAffinity` *attracts*, `podAntiAffinity` *repels*. We won't apply this to the app (it fights the anti-affinity we want), but recognize it: "co-locate with X" for latency, "keep away from X" for resilience.

---

## Chunk 7 — Taints and tolerations: the node pushes back

Everything above is the *pod* choosing nodes. **Taints** flip it: the *node* repels pods. A tainted node accepts only pods that carry a matching **toleration** — a permit. This is how you reserve nodes ("only database pods here," "keep general workloads off this GPU node").

Taint your node and watch the effect. The taint format is `key=value:effect`:

```bash
kubectl taint node docker-desktop dedicated=database:NoSchedule
```

```
node/docker-desktop tainted
```

`NoSchedule` = no new pod schedules here unless it tolerates `dedicated=database`. **Predict:** your app pods have no such toleration — what happens on the next rollout?

```bash
kubectl rollout restart deployment/webapp
kubectl get pods -l app=webapp
```

```
NAME              READY   STATUS    RESTARTS   AGE
webapp-...-old    1/1     Running   0          20m     # existing pods stay (NoSchedule ≠ eviction)
webapp-...-new    0/1     Pending   0          15s     # new pods can't schedule
```

New pods go `Pending` — the taint repels them. (Existing pods keep running; `NoSchedule` blocks *new* placement, it doesn't evict. The stricter `NoExecute` effect *would* evict.) Read the reason:

```bash
kubectl describe pod -l app=webapp | grep -A3 Events | tail -3
```

```
  Warning  FailedScheduling  ...  0/1 nodes are available: 1 node(s) had untolerated taint
                                    {dedicated: database}. ...
```

`untolerated taint {dedicated: database}` — clear. Now give the app a **toleration** so it's allowed on the tainted node. Add to the pod spec:

```yaml
    spec:
      tolerations:
        - key: dedicated
          operator: Equal
          value: database
          effect: NoSchedule
      affinity:
        # ...preferred anti-affinity from Chunk 5...
      containers:
        # ...
```

```bash
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp
```

```
NAME              READY   STATUS    RESTARTS   AGE
webapp-...-aaaa   1/1     Running   0          20s     # toleration lets it back on
webapp-...-bbbb   1/1     Running   0          20s
```

The toleration is a permit matching the taint, so the scheduler allows placement again.

> **Taint effects — the three levels:** `NoSchedule` (don't place new pods, keep existing), `PreferNoSchedule` (avoid if possible, soft), `NoExecute` (don't place *and evict* existing pods that don't tolerate). Kubernetes uses `NoExecute` taints automatically when a node goes unreachable — that's how pods get evicted off a dead node. **A toleration doesn't *attract* a pod to a tainted node; it only *permits* it.** To both reserve a node for databases *and* pull databases onto it, you pair a taint (repel others) with node affinity (attract databases). Taint + toleration + affinity is the full node-reservation pattern.

Now remove the taint so we leave the cluster clean:

```bash
kubectl taint node docker-desktop dedicated=database:NoSchedule-
```

(The trailing `-` removes the taint.)

---

## Chunk 8 — cordon & drain: taints you'll actually use

Two everyday commands are taints under the hood — for node maintenance. **`cordon`** marks a node unschedulable (a `NoSchedule` taint); **`drain`** cordons *and* evicts the pods so you can safely reboot/patch the node.

```bash
kubectl cordon docker-desktop
kubectl get nodes
```

```
NAME             STATUS                     ROLES           AGE
docker-desktop   Ready,SchedulingDisabled   control-plane   70d
```

`SchedulingDisabled` — no new pods will land. Existing ones keep running (cordon doesn't evict). On a multi-node cluster you'd then `kubectl drain docker-desktop --ignore-daemonsets` to move workloads off before maintenance — we won't drain our only node (it'd evict the whole app with nowhere to go), but know the sequence: **cordon → drain → maintain → uncordon.** Undo the cordon:

```bash
kubectl uncordon docker-desktop
kubectl get nodes
```

```
NAME             STATUS   ROLES           AGE
docker-desktop   Ready    control-plane   70d
```

Back to `Ready`. `cordon`/`drain` are the scheduling commands you'll reach for most in real operations — every node upgrade uses them.

---

## Chunk 9 — Clean end state

Strip the experimental scheduling rules back to just the resilient default (preferred anti-affinity), remove the demo labels/taint, and confirm. Set the app's affinity to only the preferred pod-anti-affinity (drop the nodeAffinity/nodeSelector/toleration demos), then:

```bash
kubectl label node docker-desktop disktype-              # remove demo label
kubectl label node docker-desktop topology.kubernetes.io/zone-   # remove demo label (if you added it)
kubectl apply -f deployment.yaml
kubectl get pods -l app=webapp -o wide
kubectl get nodes --show-labels | tr ',' '\n' | grep -c disktype   # expect 0
```

You should have the app running under HPA with a sensible preferred anti-affinity rule (harmless on one node, resilient on many), and the node back to its stock labels with no taint. That's a scheduling-aware app that behaves well on a single node *and* would spread correctly the day it moves to a real cluster.

---

## Chunk 10 — Command cheat sheet

| Goal | Command |
|---|---|
| Node labels | `kubectl get nodes --show-labels` |
| Add / remove a node label | `kubectl label node <n> key=val` / `kubectl label node <n> key-` |
| Pod → node (which node?) | `kubectl get pods -o wide` |
| Diagnose unschedulable pod | `kubectl describe pod <n>` → Events: `FailedScheduling` |
| Taint / untaint a node | `kubectl taint node <n> k=v:NoSchedule` / `...NoSchedule-` |
| Mark node unschedulable | `kubectl cordon <n>` |
| Evict pods for maintenance | `kubectl drain <n> --ignore-daemonsets` |
| Re-enable scheduling | `kubectl uncordon <n>` |

**The four levers:** `nodeSelector` (pod→node, exact). `nodeAffinity` (pod→node, rich; required=hard, preferred=soft). `podAffinity`/`podAntiAffinity` (pod→pods; `topologyKey` sets the spread domain). taints+tolerations (node→pod; toleration permits, doesn't attract). **`Pending` + `FailedScheduling` = an unsatisfiable hard rule.**

---

## Chunk 11 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — node targeting**
1. Label the node `disktype=ssd`. Add a `nodeSelector` requiring `disktype=ssd` and confirm the app runs.
2. Change the requirement to a label the node lacks. What status do the new pods reach, and what does `describe` → Events say? Name the two-word signature of an unsatisfiable placement rule.
3. Rewrite the rule as node affinity that accepts `ssd` OR `nvme` (hard) and prefers `zone-a` (soft). Explain the difference between required and preferred, and when each is appropriate.

**Challenge B — spreading replicas**
1. Add `required` pod anti-affinity on `topologyKey: kubernetes.io/hostname` for a 2-replica app. On our single node, what happens to the second pod and why is that *correct*?
2. Describe what the same rule would do on a 3-node cluster, and what happens to a 4th replica.
3. Switch to `preferred` anti-affinity. Now what happens on the single node, and why is preferred usually the better choice for app replicas?

**Challenge C — the node pushing back**
1. Taint the node `dedicated=database:NoSchedule` and roll the app. What happens to new pods vs existing pods, and why the difference?
2. Add a toleration that permits the app onto the tainted node. Does the toleration *attract* the pod there? Explain what taint+toleration+affinity together achieve.
3. Name the three taint effects and what each does. Then explain what `cordon` and `drain` are in terms of taints, and give the four-step node-maintenance sequence.

**Bonus question (mental model):** You want your database pod to run *only* on a dedicated node, and you want *nothing else* to run there. A toleration alone doesn't achieve this — explain why, then describe the exact combination of taint, toleration, and (node or pod) affinity that does, naming which piece repels the other workloads and which piece pulls the database in. Finally, explain why a cluster where every team uses `requiredDuringScheduling` everywhere tends to accumulate `Pending` pods.

---

*End of Module 10. Next: Module 11 — Locking It Down: Security *(deep-dive spike)*, where we stop running containers as root and stop pods from freely calling the Kubernetes API — securityContext (non-root, read-only filesystem, dropped capabilities) and RBAC (ServiceAccounts, Roles, RoleBindings), the two pillars of workload security the last course barely touched.*
