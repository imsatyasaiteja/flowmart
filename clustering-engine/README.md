# Flowshield-Clustering Engine

The engine's purpose is to update the vector store based on behavioral features and cluster sessions by behavior. Capability-token assignment can be connected later through nginx or Redis-backed policy code.

The FlowShield clustering engine is a FastAPI app with these requests:

- `GET /health` checks whether the engine is running.
- `POST /update-sessions` stores or replaces one session feature vector.
- `POST /token-assignment` runs clustering over stored sessions and returns labels.
- `POST /cluster-sessions` is an alias for the clustering step with a clearer name.

Redis writes are disabled by default. Redis can stay empty while clustering still works. Set `WRITE_CAPABILITIES_TO_REDIS=true` only when a later nginx/policy integration is ready to consume Redis labels.

The FlowMart server periodically posts updates and triggers clustering. External clients can also call `/token-assignment` or `/cluster-sessions` manually.

Bottlenecks: Clustering runs in $O(N^2)$ time complexity.
