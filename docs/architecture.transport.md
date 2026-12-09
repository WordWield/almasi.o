# Architecture: O Transport — local inter-process invalidation

**Status:** Host-local Unix Domain Socket transport. No TCP or distributed store.

## Responsibility

O already owns the application-level contract:

- `Memory` reports changed owner IDs when writes commit.
- ObjectChangeQueue coalesces native batches and forwards them to ObjectManager.
- `Cache` invalidates existing O entities without changing identity.

`Transport` only carries invalidation sets between processes. It never reads or transfers LMDB values. ObjectChangeQueue calls Transport.send for local batches only. Incoming messages use ObjectChangeQueue.submit(ids, is_local=False): the same ordered worker invalidates local caches before Resource delivery, without echo. A remote-first burst skips another accumulation wait; it cannot bypass preceding local changes. Transport.initialize(path) receives the canonical LMDB directory; send(ids) is a no-op without a connection to the current store.

## Layout

```text
o/
├── o.py
├── root/
│   ├── services/
│   │   ├── object_change_queue.py
│   │   ├── cache.py
│   │   └── transport.py  # Almasi O.Transport service
│   └── tests/
│       └── test_transport.py
└── daemons/
    └── transport.py      # standalone relay process, not an O carrier
```

The service derives the daemon script path from its own `__file__` with `os.path`. The editable/source layout must be retained; the repository's current setuptools `py-modules` packaging is not yet a complete standalone wheel distribution of the Almasi `root/` namespace.

## Startup and lifetime

`o.start()` defaults to **in-process only**: it does not initialize `Transport` or launch the daemon. `o.start(multiprocess=True)` activates IPC for that ontology after ObjectChangeQueue, `Memory` and ontology classes are ready. The first client starts the daemon if its Unix socket is absent. A nonblocking OS file lock prevents simultaneous processes from creating competing relays. Other clients connect to that same socket.

Ontology startup separately holds OS lifetime membership for its canonical LMDB directory, even when Transport is disabled. Admission serializes first-opener rooted collection; later openers skip startup GC while another process is alive. Transport connectivity is not proof of lifetime. This startup-only guarantee requires all sharing processes to use the updated runtime; it does not authorize live collection.

Once enabled in a process, Transport remains active for the application lifetime.
Repeated `o.start()` calls raise `RuntimeError`; transport policy is fixed at startup. There is no public Transport.close(). Its receiver worker is a daemon thread.
Each multiprocess ontology registers its existing change-queue barrier at
normal interpreter exit, after successful transport initialization. This
drains submissions preceding that barrier, including final committed deletions.
Applications must finish writes and their observation callbacks must return
without depending on already stopped execution destinations.

The daemon stops approximately three seconds after the final client disconnects. It is a normal subprocess, not a second O ontology or an Almasi service. The socket directory defaults to a private directory named `o-transport-<uid>` beneath `tempfile.gettempdir()`. `O_TRANSPORT_DIR` may specify a shared, private directory for a deployment; it must be owned by the calling UID and inaccessible to group/other users.

On initial connection, O clears its local cache before `o.start()` returns. If the daemon disconnects, clients reconnect, submit remote None to ObjectChangeQueue, and send `None` to peers to repair possibly missed invalidations.

## Wire protocol

The first frame registers the canonical LMDB directory path; the daemon acknowledges with `true`. Every subsequent frame is either a JSON list of positive owner IDs or `null` (full invalidation):

```text
client -> daemon: "/canonical/ontology/path"
daemon -> client: true
client -> daemon: [42, 57]
daemon -> peers:  [42, 57]
client -> daemon: null
daemon -> peers:  null
```

Frames are newline-separated JSON; the path is bound to the connection and is not repeated in later frames. The daemon relays a message only to other clients registered for that pathname. Clients connected to the same pathname **must actually share the same LMDB database**.

The relay uses nonblocking `selectors`, bounds input/output buffers, and
validates incoming message types and positive integer IDs. The receiving
Transport service only decodes JSON and converts non-null ID arrays to
`frozenset` for ObjectChangeQueue; it does not repeat the relay’s ID validation.
The sender serializes its ID set to a JSON list without sorting. ID order has
no meaning in the wire protocol. It does not read or authorize database
contents; access to LMDB is controlled separately.

## Guarantees and limitations

- Notifications are **invalidation hints**, not snapshots. Memory publishes
  changes only after successful LMDB commits; there is no speculative
  pre-commit fallback.
- Delivery is asynchronous and **not durable**. Reconnection prompts a full
  invalidation (`null` on the wire / `None` in Python), but there is no
  persistent replay or exactly-once guarantee. Normal interpreter exit drains
  the local change queue; peer reception remains asynchronous. Abrupt exit,
  disconnected transport and writes after the final barrier may lose hints.
- Subscription semantics are defined by Core Resource. Critical
  remote cache invalidation failures cause the ObjectChangeQueue worker to log and
  terminate the process with exit code `1` rather than retain stale data.
- This transport works between processes on **one host**. Across containers, the Unix socket directory and the actual LMDB files must be shared and correctly permissioned; merely running a daemon inside an ephemeral application container does not give it a host-independent lifecycle.
- TCP, cross-host consistency, deployment orchestration, and storage sharding are outside this feature.

## Validation

`root/tests/test_transport.py` verifies relay publication, cache invalidation before subscription callback, absence of notification loops, and ontology-path isolation. Existing `root/tests/test_object_change_queue.py` continues to verify in-process transaction semantics.

The separate daemon is intentionally infrastructure code; it never imports O.
