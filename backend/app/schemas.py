from datetime import datetime
from pydantic import BaseModel, Field


class RegisterIn(BaseModel):
    nickname: str = Field(min_length=3, max_length=15)
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    nickname: str
    password: str


class UserOut(BaseModel):
    user_id: str
    nickname: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class LobbyStateOut(BaseModel):
    status: str
    active_users: int
    video_url: str | None
    discipline: str | None
    leaderboard_top10: list[dict]


class SetVideoIn(BaseModel):
    video_url: str


class LobbyCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    max_players: int = Field(ge=2, le=10)
    playback_mode: str = Field(default="live_locked")


class LobbyReadyIn(BaseModel):
    ready: bool


class LobbyJoinOut(BaseModel):
    lobby_id: str
    joined: bool


class PlaybackSyncIn(BaseModel):
    position_sec: float = Field(ge=0.0, le=60 * 60 * 12)
    client_id: str = Field(min_length=6, max_length=64)
    is_playing: bool = True
    # "tick" — периодический опрос позиции для пайплайна,
    # "command" — явное действие пользователя (play/pause/seek), которое нужно отзеркалить в лобби.
    mode: str | None = Field(default="tick")


class PredictionTemplateOut(BaseModel):
    prediction_id: str
    title: str
    event_type: str


class PredictionsOut(BaseModel):
    discipline: str | None
    items: list[PredictionTemplateOut]


class PredictionSubmitIn(BaseModel):
    prediction_id: str
    eta_seconds: int | None = Field(default=None, ge=0, le=60 * 60)
    answer_bool: bool | None = None


class PredictionSubmitOut(BaseModel):
    submission_id: str
    accepted: bool


class LeaderboardOut(BaseModel):
    items: list[dict]
    updated_at: datetime


class LobbyListItemOut(BaseModel):
    lobby_id: str
    name: str
    max_players: int
    players_count: int
    ready_count: int
    status: str
    playback_mode: str
    playing_for_sec: int
    can_join: bool


class LobbyListOut(BaseModel):
    items: list[LobbyListItemOut]

