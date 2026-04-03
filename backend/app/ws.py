from fastapi import WebSocket

from .stream_log import record_stream_event


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: list[WebSocket] = []
        self.lobby_connections: dict[str, list[WebSocket]] = {}
        self.user_connections: dict[WebSocket, str] = {}
        self.lobby_by_ws: dict[WebSocket, str] = {}

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)

    async def connect_lobby(self, websocket: WebSocket, lobby_id: str, user_id: str | None = None) -> None:
        await self.connect(websocket)
        lid = str(lobby_id)
        self.lobby_connections.setdefault(lid, []).append(websocket)
        self.lobby_by_ws[websocket] = lid
        if user_id:
            self.user_connections[websocket] = str(user_id)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        lobby_id = self.lobby_by_ws.pop(websocket, None)
        if lobby_id and lobby_id in self.lobby_connections:
            items = self.lobby_connections[lobby_id]
            if websocket in items:
                items.remove(websocket)
            if not items:
                self.lobby_connections.pop(lobby_id, None)
        self.user_connections.pop(websocket, None)

    def lobby_websocket_count(self, lobby_id: str) -> int:
        return len(self.lobby_connections.get(str(lobby_id), []))

    async def broadcast(self, message: dict) -> None:
        record_stream_event(message)
        stale: list[WebSocket] = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                stale.append(connection)
        for item in stale:
            self.disconnect(item)

    async def broadcast_lobby(self, lobby_id: str, message: dict) -> None:
        record_stream_event(message)
        stale: list[WebSocket] = []
        for connection in self.lobby_connections.get(str(lobby_id), []):
            try:
                await connection.send_json(message)
            except Exception:
                stale.append(connection)
        for item in stale:
            self.disconnect(item)


ws_manager = ConnectionManager()

