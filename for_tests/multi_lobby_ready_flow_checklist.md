# Multi-lobby ready-flow regression checklist

## 1) Multi-lobby lifecycle
- Login as user A, create lobby `L1` with mode `live_locked`.
- Login as user B, create lobby `L2` with mode `video`.
- Verify both lobbies are visible in `/api/v1/lobbies`.
- Verify players in `L1` do not receive `L2` lobby WS updates and vice versa.

## 2) Ready and countdown branches
- For 2-player lobby: both users press ready -> status becomes `playing` with no 30s countdown.
- For 3+ player lobby: set ready count to 2 -> countdown starts from 30.
- Before countdown start, toggle ready false -> accepted.
- After countdown start, toggle ready false -> API returns `cannot_unready_after_countdown`.

## 3) Timeout kick for non-ready
- In 3+ player lobby, keep one user not-ready until timer expires.
- Verify not-ready user is removed from `lobby_members`.
- Verify ready users move to `playing`.

## 4) Refresh resiliency
- During `playing`, refresh one client page.
- Client re-joins same lobby using stored `selectedLobbyId`.
- Verify `/api/v1/lobbies/{id}/round-state` returns increasing `round_position_sec`.
- Verify resumed player sees current lobby state and member statuses.

## 5) Leave/kick data cleanup policy
- Leave from lobby while having pending predictions.
- Verify membership is removed from `lobby_members`.
- Verify awarded score ledger rows remain.
- Verify pending rows are not visible for user in lobby flow.

## 6) Join forbidden for playing lobby
- Try joining a lobby with `status=playing`.
- Verify `POST /api/v1/lobbies/{id}/join` responds with `lobby_playing`.
