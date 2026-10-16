# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Video generation agent: routes to either the Veo or the Omni backend."""

import asyncio
import base64
import io
import os
import tempfile
from typing import Any, Literal, get_args

from google.genai import types
from PIL import Image
from schemas import VideoMetadata
from schemas.duration import (
  OMNI_MAX_DURATION_SECONDS,
  OMNI_MIN_DURATION_SECONDS,
)
from schemas.media import RawMediaItem
from shared.config import config
from shared.constants import GOOGLE_GENAI_USE_VERTEXAI
from tenacity import (
  retry,
  retry_if_exception_type,
  stop_after_attempt,
  wait_exponential,
)
from utils import log
from utils import storage as storage_utils
from utils.ffmpeg import FfmpegRunner

from services.agents import base_agent

logger = log.get_logger()
ffmpeg = FfmpegRunner()

_VideoAgentBackend = Literal["veo", "omni"]

_OMNI_SUPPORT_ASPECT_RATIOS = Literal["16:9", "9:16"]
_OMNI_SUPPORT_RESOLUTIONS = Literal["360p", "720p", "1080p", "4k"]
_OMNI_SUPPORT_MAXIMUM_IMAGE_COUNT = 6

_DEFAULT_AGENT_NAMES: dict[str, str] = {
  "veo": "Veo 3 video generation model",
  "omni": "Gemini Omni model",
}

_DEFAULT_MODEL_NAMES: dict[str, str] = {
  "veo": config.get("veo_model", "veo-3.1-fast-generate-001"),
  "omni": config.get("gemini_omni_model", "gemini-omni-1.1-flash"),
}


def _build_omni_response_format(
  aspect_ratio: str,
  duration_seconds: int | None = None,
  resolution: str | None = None,
) -> dict[str, str]:
  """Builds the Interactions API `response_format` for an Omni video request.

  Optional fields are left out unless requested, so a call that sets neither
  reproduces the request the agent sent before they existed.

  Raises:
    ValueError: `duration_seconds` is not an int in 3-10, or `resolution` is
      not one of the supported values.
  """
  response_format: dict[str, str] = {
    "type": "video",
    "aspect_ratio": aspect_ratio,
  }

  if duration_seconds is not None:
    if (
      isinstance(duration_seconds, bool)
      or not isinstance(duration_seconds, int)
      or not (
        OMNI_MIN_DURATION_SECONDS
        <= duration_seconds
        <= OMNI_MAX_DURATION_SECONDS
      )
    ):
      raise ValueError(
        f"Omni duration must be an integer between {OMNI_MIN_DURATION_SECONDS} "  # noqa: E501
        f"and {OMNI_MAX_DURATION_SECONDS} seconds, got {duration_seconds!r}."
      )
    response_format["duration"] = f"{duration_seconds}s"

  if resolution is not None:
    supported = get_args(_OMNI_SUPPORT_RESOLUTIONS)
    if resolution not in supported:
      raise ValueError(
        f"Unsupported Omni resolution {resolution!r}. Expected one of {list(supported)}."  # noqa: E501
      )
    response_format["resolution"] = resolution

  return response_format


def _tag_frame_roles(text: str) -> str:
  """Prefixes the `<FIRST_FRAME>` / `<LAST_FRAME>` tags the prompt lacks.

  An explicit `[# Sources ...]` declaration binds the frames itself and is
  left untouched.
  """
  if "[# Sources" in text:
    return text
  missing = [
    tag for tag in ("<FIRST_FRAME>", "<LAST_FRAME>") if tag not in text
  ]
  if not missing:
    return text
  return f"{' '.join(missing)} {text}"


class VideoRAIFilteredError(Exception):
  """Raised when video generation is filtered due to Responsible AI (RAI) / safety policies."""  # noqa: E501

  def __init__(
    self,
    message: str,
    rai_media_filtered_count: int | None = None,
    rai_media_filtered_reasons: list[str] | None = None,
    prompt: str | None = None,
    image_uri: str | None = None,
  ):
    super().__init__(message)
    self.rai_media_filtered_count = rai_media_filtered_count
    self.rai_media_filtered_reasons = rai_media_filtered_reasons
    self.prompt = prompt
    self.image_uri = image_uri


class VideoAgent(base_agent.BaseAgent):
  """Video generation agent, backed by either Veo or Gemini Omni.

  Both backends live on one class because they share a single
  `genai_client`/`model_config` lifecycle from `BaseAgent`; the `backend`
  chosen at construction time determines which set of methods is usable,
  and which model config default applies.
  """

  def __init__(
    self,
    backend: _VideoAgentBackend = "veo",
    agent_name: str | None = None,
    model_name: str | None = None,
    model_config: dict[str, Any] | None = None,
    automatic_function_calling: bool = False,
  ):
    if backend not in _DEFAULT_MODEL_NAMES:
      raise ValueError(
        f"Unknown video agent backend: {backend!r}. "
        f"Expected one of {sorted(_DEFAULT_MODEL_NAMES)}."
      )
    self.backend: _VideoAgentBackend = backend
    if model_config is None:
      model_config = {}
    super().__init__(
      agent_name=agent_name or _DEFAULT_AGENT_NAMES[backend],
      model_name=model_name or _DEFAULT_MODEL_NAMES[backend],
      model_config=model_config,
      automatic_function_calling=automatic_function_calling,
    )

  def _require_backend(
    self, required: _VideoAgentBackend, method_name: str
  ) -> None:
    if self.backend != required:
      raise ValueError(
        f"{method_name} requires backend={required!r}, "
        f"but this VideoAgent was constructed with backend={self.backend!r}."
      )

  # ---------------------------------------------------------------------
  # Veo backend
  # ---------------------------------------------------------------------

  async def _validate_video_operation(
    self,
    operation: types.GenerateVideosOperation,
    prompt: str | None = None,
    image_uri: str | None = None,
  ) -> types.GenerateVideosResponse:
    """Waits for the video generation operation to complete and validates RAI/safety filters and errors."""  # noqa: E501
    # Waiting for the video(s) to be generated
    while not operation.done:
      await asyncio.sleep(15)
      logger.info("Waiting for the video(s) to be generated...")
      operation = await self.genai_client.aio.operations.get(operation)

    logger.info("operation.done: %s", str(operation.done))

    rai_media_filtered_count = None
    rai_media_filtered_reasons = None

    if operation.response:
      if (
        getattr(operation.response, "rai_media_filtered_count", None)
        is not None
      ):
        rai_media_filtered_count = operation.response.rai_media_filtered_count
      if (
        getattr(operation.response, "rai_media_filtered_reasons", None)
        is not None
      ):
        rai_media_filtered_reasons = (
          operation.response.rai_media_filtered_reasons
        )

    if operation.result:
      if (
        getattr(operation.result, "rai_media_filtered_count", None) is not None
      ):
        rai_media_filtered_count = operation.result.rai_media_filtered_count
      if (
        getattr(operation.result, "rai_media_filtered_reasons", None)
        is not None
      ):
        rai_media_filtered_reasons = operation.result.rai_media_filtered_reasons

    logger.info("rai_media_filtered_count: %s", rai_media_filtered_count)
    logger.info("rai_media_filtered_reasons: %s", rai_media_filtered_reasons)

    result = operation.result or operation.response
    op_error = getattr(operation, "error", None)

    if op_error:
      logger.error("Operation error: %s", str(op_error))

    is_rai_filtered = (
      rai_media_filtered_count is not None and rai_media_filtered_count > 0
    ) or bool(rai_media_filtered_reasons)

    generated_videos = result.generated_videos if result else None

    prompt_info = f" for prompt: '{prompt}'" if prompt else ""
    image_info = f" (image: '{image_uri}')" if image_uri else ""

    if is_rai_filtered and not generated_videos:
      error_msg = (
        f"Video generation failed due to Responsible AI (RAI) safety filtering{prompt_info}{image_info}. "  # noqa: E501
        f"rai_media_filtered_count: {rai_media_filtered_count}, "
        f"rai_media_filtered_reasons: {rai_media_filtered_reasons}. "
        f"The prompt or input image was blocked by safety/guideline policies. "
        f"Consider readjusting the prompt or input image to avoid safety blocks."  # noqa: E501
      )
      logger.error(error_msg)
      raise VideoRAIFilteredError(
        message=error_msg,
        rai_media_filtered_count=rai_media_filtered_count,
        rai_media_filtered_reasons=rai_media_filtered_reasons,
        prompt=prompt,
        image_uri=image_uri,
      )

    if not generated_videos:
      error_msg = (
        f"No videos were generated{prompt_info}{image_info}. Operation error: {op_error}"  # noqa: E501
        if op_error
        else f"No videos were generated{prompt_info}{image_info}."
      )  # noqa: E501
      logger.error(error_msg)
      raise Exception(error_msg)

    if is_rai_filtered:
      logger.warning(
        "Some requested videos were filtered by RAI checks (count: %s, reasons: %s), but %d video(s) were successfully generated.",  # noqa: E501
        rai_media_filtered_count,
        rai_media_filtered_reasons,
        len(generated_videos),
      )

    return result

  async def save_generated_videos(
    self,
    result: types.GenerateVideosResponse,
    output_dir: str,
    output_gcs_uri: str | None = None,
  ) -> list[str]:
    """Saves generated videos either locally or to GCS based on parameters."""
    video_items = []
    for generated_video in result.generated_videos or []:
      if generated_video.video:
        logger.info("Video has been generated")

        video_bytes = None
        if generated_video.video.video_bytes:
          video_bytes = generated_video.video.video_bytes
        elif generated_video.video.uri:
          video_bytes = await self.genai_client.aio.files.download(
            file=generated_video.video.uri
          )

        if video_bytes:
          video_items.append(
            RawMediaItem(data=video_bytes, mime_type="video/mp4")
          )
      else:
        logger.debug(f"No video has been generated: {generated_video}")

    return storage_utils.save_media_batch(
      video_items,
      output_dir,
      output_gcs_uri,
      file_prefix="video",
    )

  @retry(
    retry=retry_if_exception_type(VideoRAIFilteredError),
    wait=wait_exponential(min=10, max=60, multiplier=2),
    stop=stop_after_attempt(3),
    reraise=True,
  )
  async def text_to_videos(
    self,
    prompt: str,
    output_dir: str,
    number_of_videos: int = 2,
    negative_prompt: str = "",
    aspect_ratio: str = "16:9",
    fps: int = 24,
    duration_seconds: int = 8,
    output_gcs_uri: str | None = None,
    generate_audio: bool = False,
  ) -> list[str]:
    self._require_backend("veo", "text_to_videos")
    logger.info(f"Generating videos using {self.model_name}")
    logger.debug(self._build_request_log(prompt))

    operation: types.GenerateVideosOperation = await self.genai_client.aio.models.generate_videos(  # noqa: E501
      model=self.model_name,
      prompt=prompt,
      config=types.GenerateVideosConfig(
        # output_gcs_uri=output_gcs_uri if self.genai_client.vertexai else None,
        aspect_ratio=aspect_ratio,
        fps=fps if self.genai_client.vertexai else None,
        number_of_videos=number_of_videos,
        duration_seconds=duration_seconds,
        person_generation=("allow_all" if self.genai_client.vertexai else None),
        negative_prompt=negative_prompt,
        generate_audio=generate_audio if self.genai_client.vertexai else None,
      ),
    )

    result = await self._validate_video_operation(
      operation,
      prompt=prompt,
    )

    return await self.save_generated_videos(
      result,
      output_dir,
      output_gcs_uri,
    )

  def _process_image_bytes(
    self,
    image_bytes: bytes,
    target_aspect_ratio: float | None = None,
  ) -> tuple[types.Image, str, float]:
    with Image.open(io.BytesIO(image_bytes)) as img:
      width, height = img.size
      img_format = img.format.lower() if img.format else "png"
      # Ensure format is supported (PNG or JPEG), default to PNG otherwise
      if img_format not in ["png", "jpeg", "jpg"]:
        img_format = "png"

      if target_aspect_ratio is None:
        if width >= height:  # Landscape or square
          target_width_ratio = 16
          target_height_ratio = 9
        else:  # Portrait
          target_width_ratio = 9
          target_height_ratio = 16
        target_aspect_ratio = target_width_ratio / target_height_ratio
        aspect_ratio_str = f"{target_width_ratio}:{target_height_ratio}"
      else:
        aspect_ratio_str = ""  # Not used when target_aspect_ratio is provided

      # Padding logic
      new_width = width
      new_height = height
      padding_color = (0, 0, 0)

      current_aspect_ratio = width / height
      if current_aspect_ratio > target_aspect_ratio:
        # Image is too wide, need to add vertical padding (top/bottom)
        new_height = int(width / target_aspect_ratio)
        padding_needed_y = new_height - height
        pad_top = padding_needed_y // 2
        # pad_bottom = padding_needed_y - pad_top
        pad_left = 0
        # pad_right = 0
      else:
        # Image is too tall, need to add horizontal padding (left/right)
        new_width = int(height * target_aspect_ratio)
        padding_needed_x = new_width - width
        pad_left = padding_needed_x // 2
        # pad_right = padding_needed_x - pad_left
        pad_top = 0
        # pad_bottom = 0

      # Create a new image with the target dimensions and padding color
      new_img = Image.new(img.mode, (new_width, new_height), padding_color)

      # Paste the original image onto the center of the new image
      new_img.paste(img, (pad_left, pad_top))

      out_io = io.BytesIO()
      new_img.save(out_io, format=img_format.upper())
      out_bytes = out_io.getvalue()

      mime_type = f"image/{img_format}"
      if img_format == "jpg":
        mime_type = "image/jpeg"

      return (
        types.Image(image_bytes=out_bytes, mime_type=mime_type),
        aspect_ratio_str,
        target_aspect_ratio,
      )

  @retry(
    retry=retry_if_exception_type(VideoRAIFilteredError),
    wait=wait_exponential(min=30, max=60, multiplier=2),
    stop=stop_after_attempt(3),
    reraise=True,
  )
  async def image_to_videos(
    self,
    first_frame_bytes: bytes,
    prompt: str,
    output_dir: str,
    number_of_videos: int = 2,
    negative_prompt: str = "",
    aspect_ratio: str = "16:9",
    fps: int = 24,
    duration_seconds: int = 8,
    last_frame_bytes: bytes | None = None,
    output_gcs_uri: str | None = None,
    generate_audio: bool = False,
    image_uri: str | None = None,
  ) -> list[str]:
    self._require_backend("veo", "image_to_videos")
    logger.info(f"Generating videos using {self.model_name}")
    logger.debug(self._build_request_log(prompt))

    first_frame_img, aspect_ratio, target_ratio = self._process_image_bytes(
      first_frame_bytes,
    )

    last_frame_img = None
    if last_frame_bytes:
      last_frame_img, _, _ = self._process_image_bytes(
        last_frame_bytes,
        target_aspect_ratio=target_ratio,
      )

    operation: types.GenerateVideosOperation = (
      await self.genai_client.aio.models.generate_videos(  # noqa: E501
        model=self.model_name,
        prompt=prompt,
        image=first_frame_img,
        config=types.GenerateVideosConfig(
          aspect_ratio=aspect_ratio,
          fps=fps if self.genai_client.vertexai else None,
          number_of_videos=number_of_videos,
          duration_seconds=duration_seconds,
          person_generation=(
            "allow_all" if self.genai_client.vertexai else None
          ),
          negative_prompt=negative_prompt,
          generate_audio=generate_audio if self.genai_client.vertexai else None,
          last_frame=last_frame_img if self.genai_client.vertexai else None,
        ),
      )
    )

    result = await self._validate_video_operation(
      operation,
      prompt=prompt,
      image_uri=image_uri,
    )

    video_output = await self.save_generated_videos(
      result,
      output_dir,
      output_gcs_uri,
    )

    if video_output:
      logger.info(f"Video generation completed. Output saved to {video_output}")
      return video_output
    else:
      raise Exception(
        "Video generation failed: no output directory was created.",  # noqa: E501
      )

  # ---------------------------------------------------------------------
  # Omni backend
  # ---------------------------------------------------------------------

  async def generate_video(
    self,
    text: str,
    image_gcs_uris: list[str],
    output_dir: str,
    aspect_ratio: _OMNI_SUPPORT_ASPECT_RATIOS = "16:9",
    output_gcs_uri: str | None = None,
    duration_seconds: int | None = None,
    resolution: _OMNI_SUPPORT_RESOLUTIONS | None = None,
    last_frame_gcs_uri: str | None = None,
  ) -> VideoMetadata:
    """Generates a video with Omni from text and optional images.

    Args:
      text: The prompt.
      image_gcs_uris: Images sent with the prompt (first frame or references).
      output_dir: Local scratch directory.
      aspect_ratio: `"16:9"` or `"9:16"`.
      output_gcs_uri: GCS destination for the generated video.
      duration_seconds: Clip length, an integer from 3 to 10. Omitted from the
        request when None, leaving the length to the model.
      resolution: Output resolution. Omitted when None (the API default is
        720p).
      last_frame_gcs_uri: Image the video should end on. Needs exactly one
        first-frame image in `image_gcs_uris`.
    """
    self._require_backend("omni", "generate_video")
    logger.info(f"Executing generate video using {self.model_name}")

    if len(image_gcs_uris) > _OMNI_SUPPORT_MAXIMUM_IMAGE_COUNT:
      raise ValueError(
        f"Too many images provided. Maximum number of images is {_OMNI_SUPPORT_MAXIMUM_IMAGE_COUNT}."  # noqa: E501
      )

    if not text:
      raise ValueError("Text prompt is required for video generation.")

    if last_frame_gcs_uri and len(image_gcs_uris) != 1:
      raise ValueError(
        "A last frame requires exactly one first frame image in "
        f"image_gcs_uris, got {len(image_gcs_uris)}."
      )

    response_format = _build_omni_response_format(
      aspect_ratio, duration_seconds, resolution
    )

    logger.info(f"Processing {len(image_gcs_uris)} images.")

    logger.info(
      f"Creating video using {self.model_name} with response format {response_format}"  # noqa: E501
    )

    inputs: list[dict[str, Any]] = []
    for image_gcs_uri in image_gcs_uris:
      uri, mime_type = await self._resolve_media_uri(image_gcs_uri, "image/png")
      inputs.append({"type": "image", "uri": uri, "mime_type": mime_type})
    if last_frame_gcs_uri:
      uri, mime_type = await self._resolve_media_uri(
        last_frame_gcs_uri, "image/png"
      )
      inputs.append({"type": "image", "uri": uri, "mime_type": mime_type})
      text = _tag_frame_roles(text)
    inputs.append({"type": "text", "text": text})

    interaction = await self.genai_client.aio.interactions.create(
      model=self.model_name,
      input=inputs,
      response_format=response_format,
      timeout=600,
    )

    return await self._process_and_save_interaction_output(
      interaction=interaction,
      output_dir=output_dir,
      output_gcs_uri=output_gcs_uri,
    )

  async def generate_video_from_references(
    self,
    text: str,
    image_gcs_uris: list[str],
    output_dir: str,
    aspect_ratio: _OMNI_SUPPORT_ASPECT_RATIOS = "16:9",
    output_gcs_uri: str | None = None,
    duration_seconds: int | None = None,
    resolution: _OMNI_SUPPORT_RESOLUTIONS | None = None,
  ) -> VideoMetadata:
    """Generates a video with Omni guided by reference images.

    `duration_seconds` and `resolution` behave as in `generate_video`.
    """
    self._require_backend("omni", "generate_video_from_references")
    logger.info(
      f"Executing generate video from reference using {self.model_name}"
    )

    if len(image_gcs_uris) > _OMNI_SUPPORT_MAXIMUM_IMAGE_COUNT:
      raise ValueError(
        "Too many images provided. Maximum number of images is "
        f"{_OMNI_SUPPORT_MAXIMUM_IMAGE_COUNT}."
      )

    if not text:
      raise ValueError("Text prompt is required for video generation.")

    response_format = _build_omni_response_format(
      aspect_ratio, duration_seconds, resolution
    )

    logger.info(f"Processing {len(image_gcs_uris)} images.")

    logger.info(
      f"Creating video using {self.model_name} with response format {response_format}"  # noqa: E501
    )

    inputs: list[dict[str, Any]] = []
    for image_gcs_uri in image_gcs_uris:
      uri, mime_type = await self._resolve_media_uri(image_gcs_uri, "image/png")
      inputs.append({"type": "image", "uri": uri, "mime_type": mime_type})
    if text:
      inputs.append({"type": "text", "text": text})

    interaction = await self.genai_client.aio.interactions.create(
      model=self.model_name,
      input=inputs,
      generation_config={
        "video_config": {
          "task": "reference_to_video",
        }
      },
      response_format=response_format,
      timeout=600,
    )

    return await self._process_and_save_interaction_output(
      interaction=interaction,
      output_dir=output_dir,
      output_gcs_uri=output_gcs_uri,
    )

  async def edit_video(
    self,
    text: str,
    video_gcs_uri: str,
    output_dir: str,
    aspect_ratio: _OMNI_SUPPORT_ASPECT_RATIOS = "16:9",
    output_gcs_uri: str | None = None,
  ) -> VideoMetadata:
    self._require_backend("omni", "edit_video")
    logger.info(f"Executing stateful video editing using {self.model_name}")

    if not text:
      raise ValueError("Text prompt is required for video editing.")

    logger.info(
      f"Editing video: {video_gcs_uri} with text prompt: {text} | Aspect ratio: {aspect_ratio}"  # noqa: E501
    )

    video_uri, video_mime_type = await self._resolve_media_uri(
      video_gcs_uri, "video/mp4"
    )
    inputs: list[dict[str, Any]] = [
      {"type": "video", "uri": video_uri, "mime_type": video_mime_type},
      {"type": "text", "text": text},
    ]

    interaction = await self.genai_client.aio.interactions.create(
      model=self.model_name,
      input=inputs,
    )

    return await self._process_and_save_interaction_output(
      interaction=interaction,
      output_dir=output_dir,
      output_gcs_uri=output_gcs_uri,
    )

  async def _resolve_media_uri(
    self, gcs_uri: str, mime_type: str
  ) -> tuple[str, str]:
    """Resolve a gs:// URI into a URI the Interactions API can read.

    Vertex AI's backend can dereference gs:// URIs directly, but the public
    Gemini API cannot: the media must be uploaded via the Files API first
    and referenced by the returned file URI, or the request is rejected
    with `400 invalid_argument`.
    """
    if GOOGLE_GENAI_USE_VERTEXAI:
      return gcs_uri, mime_type

    data = storage_utils.download_bytes_from_gcs(gcs_uri)
    uploaded_file = await self.genai_client.aio.files.upload(
      file=io.BytesIO(data),
      config=types.UploadFileConfig(mime_type=mime_type),
    )
    uploaded_file = await self._wait_for_file_active(uploaded_file)
    return uploaded_file.uri, uploaded_file.mime_type or mime_type

  async def _wait_for_file_active(
    self,
    file_obj: Any,
    poll_interval: float = 2.0,
    max_attempts: int = 60,
  ) -> Any:
    """Poll a Files API upload until it leaves the PROCESSING state."""
    attempt = 0
    while attempt < max_attempts:
      state = getattr(file_obj, "state", None)
      state_name = getattr(state, "name", str(state))
      if state_name == "ACTIVE":
        return file_obj
      if state_name == "FAILED":
        raise Exception(
          f"Files API upload failed to process: {getattr(file_obj, 'name', '')}"  # noqa: E501
        )
      await asyncio.sleep(poll_interval)
      file_obj = await self.genai_client.aio.files.get(name=file_obj.name)
      attempt += 1
    raise TimeoutError(
      f"Files API upload did not become ACTIVE in time: {getattr(file_obj, 'name', '')}"  # noqa: E501
    )

  async def _process_and_save_interaction_output(
    self,
    interaction: Any,
    output_dir: str,
    output_gcs_uri: str | None = None,
  ) -> VideoMetadata:
    """Helper to extract video bytes from interaction and save to GCS."""
    output_video = getattr(interaction, "output_video", None)
    if not output_video:
      raise Exception(
        f"No video generated by Omni model ({self.model_name}). Status: {getattr(interaction, 'status', 'unknown')}, "  # noqa: E501
      )

    video_bytes: bytes | None = None
    video_mime_type: str = getattr(output_video, "mime_type", "video/mp4")

    if getattr(output_video, "data", None):
      video_bytes = base64.b64decode(output_video.data)
    elif getattr(output_video, "uri", None):
      video_bytes = await self.genai_client.aio.files.download(
        file=output_video.uri
      )

    if not video_bytes:
      raise Exception("No video bytes returned from Omni interaction output.")

    with tempfile.TemporaryDirectory() as temp_dir:
      local_video_path = os.path.join(temp_dir, "omni_output.mp4")
      with open(local_video_path, "wb") as f:
        f.write(video_bytes)
      duration_seconds = ffmpeg.get_video_duration(local_video_path)

    logger.info("Saving video output")

    gcs_uris: list[str] = storage_utils.save_media_batch(
      media_items=[RawMediaItem(data=video_bytes, mime_type=video_mime_type)],
      output_dir=output_dir,
      output_gcs_uri=output_gcs_uri,
      file_prefix="video",
    )
    return VideoMetadata(gcs_uris[0], duration_seconds=duration_seconds)
