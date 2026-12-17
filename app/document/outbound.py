from datetime import datetime
from typing import Optional

from ninja import Schema


class SpaceResponseSchema(Schema):
    id: int
    workspace_id: int
    kind: str
    owner_id: Optional[int]
    root_folder_id: int


class FolderResponseSchema(Schema):
    id: int
    space_id: int
    parent_id: Optional[int]
    name: str
    is_root: bool
    path: str
    created_at: datetime


class FileResponseSchema(Schema):
    id: int
    workspace_id: int
    space_id: int
    space_kind: str
    folder_id: int
    original_filename: str
    content_type: str
    size: int
    uploaded_by_id: Optional[int]
    path: str
    index_status: str
    index_source: str
    description_ko: str
    tags_ko: list[str]
    content_hash: str
    created_at: datetime
    updated_at: datetime


class FileDetailResponseSchema(FileResponseSchema):
    extracted_text: str
    error: str


class UploadResponseSchema(Schema):
    upload_url: str
    object_key: str
    content_type: str
    expires_in: int
    estimated_seconds: int


class DownloadResponseSchema(Schema):
    url: str
    expires_in: int
    estimated_seconds: int


class SearchHitSchema(Schema):
    id: int
    original_filename: str
    folder_id: int
    folder_path: str
    content_type: str
    space_kind: str
    media_kind: str
    tags_ko: list[str]
    index_status: str
    description_ko: str
    score: float


class SyncCursorResponseSchema(Schema):
    cursor: int


class ChangeResponseSchema(Schema):
    id: int
    space_id: int
    entity: str
    entity_id: int
    op: str
    payload: dict
    created_at: datetime


class ChangeListResponseSchema(Schema):
    changes: list[ChangeResponseSchema]
    next_cursor: int


class MailLogResponseSchema(Schema):
    id: int
    file_id: int
    sender_id: Optional[int]
    recipients: list
    subject: str
    status: str
    sent_at: Optional[datetime]
    error: str
    created_at: datetime


class UploadLinkResponseSchema(Schema):
    url: str
    direct_url: str
    expires_in: int
    folder_id: int
    space_kind: str
    location: str


class SavedFileSchema(Schema):
    id: int
    original_filename: str
    path: str
    size: int
    content_type: str
    index_status: str


class SavedFileLocationSchema(SavedFileSchema):
    location: str
    folder_id: int
    space_kind: str


class FailedFileSchema(Schema):
    file_name: str
    detail: str


class AttachmentSaveResponseSchema(Schema):
    location: str
    folder_id: int
    space_kind: str
    saved: list[SavedFileSchema]
    failed: list[FailedFileSchema]


class LinkTicketResponseSchema(Schema):
    upload_url: str
    content_type: str
    expires_in: int
    estimated_seconds: int
    ticket: str


class LinkFolderChildSchema(Schema):
    id: int
    name: str


class LinkFolderResponseSchema(Schema):
    id: int
    parent_id: Optional[int]
    location: str
    folders: list[LinkFolderChildSchema]
