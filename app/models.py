from __future__ import annotations

import datetime as dt
from datetime import date, datetime
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Str8 = Annotated[str, StringConstraints(max_length=8)]
Str16 = Annotated[str, StringConstraints(max_length=16)]
Str32 = Annotated[str, StringConstraints(max_length=32)]
Str64 = Annotated[str, StringConstraints(max_length=64)]
Str128 = Annotated[str, StringConstraints(max_length=128)]
Str255 = Annotated[str, StringConstraints(max_length=255)]

T = TypeVar("T")


class Base(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int


class WordListItemResponse(BaseModel):
    id: int
    name: str
    type_name: str | None = None
    def_count: int = 0


class WordResponse(Base):
    name: str
    type_id: int
    event_start_id: int
    event_end_id: int | None
    origin: Str128 | None
    origin_x: Str64 | None
    match: Str8 | None
    rank: Str8 | None
    year: int | None
    notes: dict[str, str] | None


class DefinitionResponse(Base):
    word_id: int
    position: int
    body: str
    usage: Str64 | None
    grammar_code: Str8 | None
    slots: int | None
    case_tags: Str16 | None
    language: Str16 | None
    notes: Str255 | None = None


class AuthorResponse(Base):
    abbreviation: Str64
    full_name: Str64 | None
    notes: Str128 | None
    word_count: int = 0


class TypeResponse(Base):
    type_: Str16
    type_x: Str16
    group: Str16
    parentable: bool
    description: Str255 | None
    word_count: int = 0


class EventResponse(Base):
    event_id: int
    name: Str64
    date: date
    definition: str
    annotation: Str16
    suffix: Str16


class KeyResponse(Base):
    word: Str64
    language: Str16


class SettingResponse(Base):
    date: datetime
    db_version: int
    last_word_id: int
    db_release: Str16


class SyllableResponse(Base):
    name: Str8
    type_: Str32
    allowed: bool


class AuthorDetailedResponse(AuthorResponse):
    contribution: list[WordResponse] | None


class DefinitionDetailedResponse(DefinitionResponse):
    source_word: WordResponse
    keys: list[KeyResponse] | None


class EventDetailedResponse(EventResponse):
    deprecated_words: list[WordResponse] | None
    appeared_words: list[WordResponse] | None


class KeyDetailedResponse(KeyResponse):
    definitions: list[DefinitionResponse] | None


class TypeDetailedResponse(TypeResponse):
    words: list[WordResponse] | None


class SettingDetailedResponse(SettingResponse):
    pass


class SyllableDetailedResponse(SyllableResponse):
    pass


class WordDetailedResponse(WordResponse):
    authors: list[AuthorResponse]
    type: TypeResponse
    event_start: EventResponse
    event_end: EventResponse | None = None
    definitions: list[DefinitionResponse]
    derivatives: list[WordResponse] | None
    affixes: list[WordResponse] | None = None
    djifoa: list[WordResponse] | None = None
    complexes: list[WordResponse] | None
    parents: list[WordResponse] | None
    spellings: list[str] = []


class WordV2DetailedResponse(WordResponse):
    authors: list[AuthorResponse]
    type: TypeResponse
    event_start: EventResponse
    event_end: EventResponse | None = None
    definitions: list[DefinitionResponse]
    derivatives: list[WordResponse]
    djifoa: list[WordResponse]
    complexes: list[WordResponse]
    parents: list[WordResponse]
    spellings: list[str] = []


class ResponseModel(BaseModel):
    result: bool
    skipped_arguments: list[str] | None
    case_sensitive: bool
    detailed: bool
    total: int | None = None
    count: int
    limit: int | None = None
    offset: int | None = None
    data: list[Any]


class StatsSettingsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    db_version: int
    db_release: str
    last_word_id: int
    date: datetime | date


class StatsResponse(BaseModel):
    word_count: int
    definition_count: int
    event_count: int
    type_count: int
    author_count: int
    affix_count: int
    spelling_count: int
    definitions_by_language: dict[str, int] = Field(default_factory=dict)
    key_count: int = 0
    keys_by_language: dict[str, int] = Field(default_factory=dict)
    settings: StatsSettingsResponse | None = None


class HealthResponse(BaseModel):
    status: str
    database: str


class ChangeLogItem(BaseModel):
    id: int
    op_id: str
    entity_type: str
    entity_id: int
    action: str
    actor: str
    actor_user_id: int | None = None
    source: str
    created_at: str
    client_created_at: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    reverted_by: int | None = None


class ChangeLogPage(BaseModel):
    items: list[ChangeLogItem]
    latest_change_id: int
    min_available_change_id: int
    has_more: bool


class SyncStatusResponse(BaseModel):
    latest_change_id: int
    min_available_change_id: int
    server_time: str
    db_version: int | None = None
    db_release: str | None = None


class SyncOperation(BaseModel):
    op_id: str = Field(..., min_length=1, max_length=128)
    entity_type: str
    entity_id: int
    action: str
    created_at: str | None = None
    base_change_id: int | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    force: bool = False


class SyncPushRequest(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=128)
    base_change_id: int = Field(default=0, ge=0)
    operations: list[SyncOperation] = Field(..., max_length=100)


class SyncOpResult(BaseModel):
    op_id: str
    status: str
    entity_type: str | None = None
    local_entity_id: int | None = None
    server_entity_id: int | None = None
    server_change_id: int | None = None
    remote_change_id: int | None = None
    remote_actor: str | None = None
    reason: str | None = None
    conflict_fields: list[str] | None = None
    local: dict[str, Any] | None = None
    remote: dict[str, Any] | None = None
    message: str | None = None


class SyncPushResponse(BaseModel):
    latest_change_id: int
    applied_count: int
    duplicate_count: int
    conflict_count: int
    error_count: int
    id_map: dict[str, dict[str, int]]
    results: list[SyncOpResult]


class RestoreResult(BaseModel):
    entity_type: str
    entity_id: int
    word_id: int | None = None
    restore_change_id: int


class DeleteResponse(BaseModel):
    change_id: int


class MeResponse(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    permissions: list[str]
    providers: list[str]
    settings: dict[str, Any]
    created_at: str | None = None
    last_seen_at: str | None = None


class MeUpdate(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)


class UserAdminItem(BaseModel):
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    providers: list[str]
    created_at: str
    last_seen_at: str | None = None


class UserAdminCreate(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=120)
    role: str = Field(default="viewer", pattern="^(viewer|editor|admin)$")
    is_active: bool = True


class UserAdminUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, pattern="^(viewer|editor|admin)$")
    is_active: bool | None = None


class ApiTokenItem(BaseModel):
    id: int
    token_prefix: str
    label: str
    expires_at: str | None = None
    revoked_at: str | None = None
    created_at: str
    last_used_at: str | None = None


class ApiTokenCreate(BaseModel):
    label: str = Field(default="default", min_length=1, max_length=120)
    expires_at: str | None = None


class ApiTokenCreatedResponse(ApiTokenItem):
    token: str


class PaginatedResponse(BaseModel, Generic[T]):
    result: bool = True
    total: int
    count: int
    limit: int
    offset: int
    data: list[T]


class WordCreate(BaseModel):
    id_old: int
    name: Str64
    type_id: int
    event_start_id: int
    event_end_id: int | None = None
    tid_old: int | None = None
    origin: Str128 | None = None
    origin_x: Str64 | None = None
    match: Str8 | None = None
    rank: Str8 | None = None
    year: int | None = None
    notes: dict[str, str] | None = None


class WordUpdate(BaseModel):
    name: Str64 | None = None
    type_id: int | None = None
    event_start_id: int | None = None
    event_end_id: int | None = None
    origin: Str128 | None = None
    origin_x: Str64 | None = None
    match: Str8 | None = None
    rank: Str8 | None = None
    year: int | None = None
    notes: dict[str, str] | None = None


class DefinitionCreate(BaseModel):
    position: int = 0
    body: str
    usage: Str64 | None = None
    grammar_code: Str8 | None = None
    slots: int | None = None
    case_tags: Str16 | None = None
    language: Str16 | None = "en"
    notes: Str255 | None = None
    keys: list[Str64] | None = None


class DefinitionUpdate(BaseModel):
    position: int | None = None
    body: str | None = None
    usage: Str64 | None = None
    grammar_code: Str8 | None = None
    slots: int | None = None
    case_tags: Str16 | None = None
    language: Str16 | None = None
    notes: Str255 | None = None
    keys: list[Str64] | None = None


class AuthorCreate(BaseModel):
    abbreviation: Str64
    full_name: Str64 | None = None
    notes: Str128 | None = None


class AuthorUpdate(BaseModel):
    abbreviation: Str64 | None = None
    full_name: Str64 | None = None
    notes: Str128 | None = None


class EventCreate(BaseModel):
    event_id: int
    name: Str64
    date: date
    definition: str
    annotation: Str16
    suffix: Str16


class EventUpdate(BaseModel):
    event_id: int | None = None
    name: Str64 | None = None
    date: dt.date | None = None
    definition: str | None = None
    annotation: Str16 | None = None
    suffix: Str16 | None = None


class TypeCreate(BaseModel):
    type_: Str16
    type_x: Str16
    group: Str16
    parentable: bool
    description: Str255 | None = None


class TypeUpdate(BaseModel):
    type_: Str16 | None = None
    type_x: Str16 | None = None
    group: Str16 | None = None
    parentable: bool | None = None
    description: Str255 | None = None


class SyllableCreate(BaseModel):
    name: Str8
    type_: Str32
    allowed: bool


class SyllableUpdate(BaseModel):
    name: Str8 | None = None
    type_: Str32 | None = None
    allowed: bool | None = None


class KeyCreate(BaseModel):
    word: Str64
    language: Str16


class KeyUpdate(BaseModel):
    word: Str64 | None = None
    language: Str16 | None = None


class SearchHit(BaseModel):
    word_id: int
    word_name: str
    type_name: str | None
    grammar: str | None
    language: str | None
    snippet: str
    match_count: int


class EventWordsResponse(BaseModel):
    event_id: int
    appeared: list[WordResponse]
    deprecated: list[WordResponse]
