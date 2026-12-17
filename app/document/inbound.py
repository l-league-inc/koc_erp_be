from typing import Literal, Optional

from ninja import Field, Schema


class FolderCreateSchema(Schema):
    parent_id: int
    name: str


class FolderUpdateSchema(Schema):
    name: Optional[str] = None
    parent_id: Optional[int] = None


class UploadRequestSchema(Schema):
    folder_id: int
    file_name: str
    content_type: str = "application/octet-stream"
    size: int


class FileCreateSchema(Schema):
    folder_id: int
    object_key: str
    original_filename: str
    content_type: str
    size: int
    content_hash: str = ""


class FileUpdateSchema(Schema):
    folder_id: Optional[int] = None
    original_filename: Optional[str] = None


class FileReplaceUploadSchema(Schema):
    content_type: str = "application/octet-stream"
    size: int
    base_hash: str = ""


class FileReplaceSchema(Schema):
    object_key: str
    content_type: str
    size: int
    base_hash: str = ""
    content_hash: str


class UploadTargetSchema(Schema):
    folder_id: Optional[int] = Field(
        None, description="저장할 폴더 id입니다. 있으면 space_kind는 보지 않습니다."
    )
    space_kind: Literal["shared", "personal"] = Field(
        "personal",
        description="folder_id가 없을 때 저장할 곳입니다. shared는 전 직원이 보는 공유 문서함, personal은 본인만 보는 내 문서함입니다.",
    )


class ChatFileSchema(Schema):
    """ChatGPT가 첨부했거나 만든 파일마다 넘기는 값입니다. 필드 이름과 필수 여부는 Apps SDK 규격입니다."""

    download_url: str
    file_id: str
    mime_type: str = ""
    file_name: str = ""


class AttachmentSaveSchema(UploadTargetSchema):
    files: list[ChatFileSchema]


class TextSaveSchema(UploadTargetSchema):
    file_name: str = Field(..., description="확장자까지 넣습니다. txt, md, csv, tsv, json만 됩니다.")
    content: str = Field(..., description="파일 전체 내용입니다. 1MB까지입니다.")


class LinkTicketSchema(Schema):
    file_name: str
    content_type: str = ""
    size: int
    folder_id: Optional[int] = None


class LinkCompleteSchema(Schema):
    ticket: str
