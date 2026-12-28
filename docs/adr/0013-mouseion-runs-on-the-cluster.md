# Mouseion runs on the cluster

**Status: accepted.**

Mouseion runs with Compose on dev01, from a checkout. Updating it is manual, and
the platform serves no real app. The cluster has a place for Mouseion, but
Mouseion could not run there today: the database and the object store refuse the
**Nodes**, the LLM features that live Mouseion uses are off, and nothing can tell
whether a deployed Mouseion works.

The decisions below cover two specs.
[justin-hayes/mouseion#4455](https://github.com/justin-hayes/mouseion/issues/4455)
changes everything that can change ahead of the move, with no outage.
[justin-hayes/mouseion#4453](https://github.com/justin-hayes/mouseion/issues/4453)
is the move itself: one short outage, with the same database and files, so
learners lose nothing.

The clients in §1 are Nodes, not Pods, because Pod traffic leaves the cluster
with the Node's address. That is the only address the database and the object
store see.

## Decision

### §1 The Nodes are clients of Mouseion's database and bucket

The three Nodes are clients of the `mouseion` database login and bucket, by exact
address. dev01 stays a client until §5. The read-only login stays on dev01.

### §2 LLM features are on in the cluster

LLM features are on in the cluster. The key is `mouseion.llm.api-key` in
Bitwarden's `mouseion` project. The web server may reach `api.openai.com:443`.

### §3 Mouseion becomes `active`, and `MouseionReady` proves it

Mouseion's lifecycle state becomes `active`. `MouseionReady` proves it with the
gates `mouseion-active`, `mouseion-deployed` and `mouseion-serving`, beside
`PlatformReady`, `mouseion-bindings` and `mouseion-inputs`.
`MouseionOnboardingReady` is removed after the move.

### §4 The old and new servers never run together

The Compose and cluster servers never run together. The way back is Compose, for
as long as both use the same schema. Limit: 60 minutes of outage.

### §5 Compose on dev01 is retired after acceptance

After seven days with `MouseionReady` granted on the first and last, Compose on
dev01 is removed, with its secrets and its access.

## Consequences

- §1 amends `DATA-04` and `OBJ-05`, §2 amends `DATA-08` only where it says dev01
  holds the live copy of secrets, and §3 amends `READY-06`. §1 is the later
  admission of the Nodes that
  [ADR 0004](0004-shared-postgresql-on-db01.md) §5 left open, and it extends the
  client list in [ADR 0007](0007-garage-on-obj01.md) §2.
- The address check cannot tell Mouseion's Pods from other Pods on the same Node.
  The cluster's network policy, which lets only Mouseion's web server reach the
  two services (`WORKLOAD-09`), and Mouseion's own login and key keep other
  **Workloads** out.
- `MouseionReady` leaves out `mouseion-release`. That gate requires that Mouseion
  is absent, so it cannot pass once Mouseion is deployed. `mouseion-deployed`
  compares the running images with the pinned digests instead.
- `MouseionOnboardingReady` also requires that Mouseion is absent. It keeps
  working until the move, and cannot pass after it.
- Until the move, `MouseionReady` is withheld. Its three new gates start on the
  readiness allowlist, each naming the move ticket.
- No new Mouseion release is deployed until the move is accepted, so that the
  schema stays the same and the way back in §4 stays open.
- The 60 minutes in §4 apply `LIFE-05` to the move: if the outage passes them, the
  operator goes back to Compose.
- §5 removes dev01 as a client of the `mouseion` login and bucket. The read-only
  login stays, and Mouseion's accounts and data are not deleted.

## Considered Options

Client admission:

- **All three Nodes, by exact address**: chosen. The move then does not depend on
  where a Pod lands, and nothing else on the network gains access.
- **The read-only login from the Nodes too**: rejected. The cluster would hold
  access it does not need.

LLM features:

- **On, with the key from Bitwarden**: chosen. Glosses, translations and Study
  material keep being made after the move, and no secret is copied by hand.
- **Off in the cluster**: rejected. The move would cost learners features they
  have today.

Move:

- **Stop Compose, then start the cluster's server**: chosen. It costs one short
  outage.
- **Run both during the move**: rejected. Two versions would share one schema and
  one job queue.
- **Remove Compose at the move**: rejected. Without a way back that takes minutes,
  a bad move would be an emergency.
