"""运行配置的读取与修改。持久化逻辑在 app.core.runtime_settings。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core import runtime_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    segment_enabled: bool | None = None
    segment_duration: int | None = Field(default=None, ge=1, le=7200)
    static_process_enabled: bool | None = None
    static_process_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    static_frame_drop_enabled: bool | None = None
    static_recovery_enabled: bool | None = None
    small_video_merge_enabled: bool | None = None
    small_video_min_duration: int | None = Field( default=None,ge=1,le=7200,)    
    anonymize_face: bool | None = None
    face_blur_strength: int | None = Field( default=None, ge=1, le=10, )
    face_expand_scale: float | None = Field( default=None, ge=1.0, le=2.5, ) 
    anonymize_person: bool | None = None
    person_anonymize_part: str | None = Field( default=None, pattern="^(head|body)$", )  # person_anonymize_part: Literal["head", "body"] | None = None
    person_blur_strength: int | None = Field(default=None, ge=1, le=10)
    person_head_ratio: float | None = Field(default=None, ge=0.10, le=0.80)
    preserve_human_motion: bool | None = None
    preserve_dynamic_ratio: float | None = Field(default=None, ge=0.01, le=0.99)
    preserve_dynamic_gap_merge_threshold: float | None = Field(default=None, ge=0.0, le=10.0)
    anonymize_plate: bool | None = None
    anonymize_text: bool | None = None                                            # 新增
    text_conf: float | None = Field(default=None, ge=0.01, le=1.0)                # 新增
    text_iou_threshold: float | None = Field(default=None, ge=0.01, le=1.0)       # 新增
    text_expand_scale: float | None = Field(default=None, ge=1.0, le=2.0)         # 新增    
    blur_method: str | None = Field(default=None, pattern="^(pixelate|gaussian)$")
    merge_enabled: bool | None = None
    video_compress_enabled: bool | None = None
    min_resolution: int | None = Field(default=None, ge=144, le=2160)
    max_concurrent_tasks: int | None = Field(default=None, ge=1, le=16)
    anonymize_parallel_segments: int | None = Field(default=None, ge=1, le=16)
    anonymize_batch_size: int | None = Field(default=None, ge=1, le=16)
    anonymize_imgsz: int | None = Field(default=None, ge=320, le=1280)
    gpu_mem_threshold: float | None = Field(default=None, ge=0.1, le=1.0)

    tracking_enabled: bool | None = None
    tracking_track_buffer: int | None = Field(default=None, ge=1, le=120)
    tracking_high_thresh: float | None = Field(default=None, ge=0.0, le=1.0)
    tracking_low_thresh: float | None = Field(default=None, ge=0.0, le=1.0)
    tracking_new_track_thresh: float | None = Field(default=None, ge=0.0, le=1.0)
    tracking_match_thresh: float | None = Field(default=None, ge=0.0, le=1.0)
    tracking_smooth_alpha: float | None = Field(default=None, ge=0.0, le=1.0)
    tracking_predict_lost: bool | None = None

@router.get("")
def get_settings() -> dict[str, Any]:
    return runtime_settings.get_settings()


@router.put("")
def update_settings(patch: SettingsPatch) -> dict[str, Any]:
    payload = patch.model_dump(exclude_unset=True, exclude_none=True)
    if not payload:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")
    try:
        return runtime_settings.update_settings(payload)
    except runtime_settings.SettingsValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        logger.exception("写入配置失败")
        raise HTTPException(status_code=500, detail="配置写入失败") from exc