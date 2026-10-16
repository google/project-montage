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

"""Omni model video generation services for Project Montage."""

import math
from typing import Literal

from google.genai import types
from schemas import VideoMetadata
from schemas.duration import (
  OMNI_MAX_DURATION_SECONDS,
  OMNI_MIN_DURATION_SECONDS,
)
from utils import log
from utils.image import convert_image_to_part

from services.agents.factory import AgentFactory
from services.agents.text_agent import GeminiAgent

logger = log.get_logger()

_OMNI_VIDEO_TASKS = Literal[
  "text_to_video", "image_to_video", "reference_to_video", "edit"
]


def _omni_request_duration(
  duration_seconds: int, transition_buffer_seconds: float
) -> int:
  """The clip length to request: net duration plus the transition buffer.

  The same whole number goes to the prompt timecode and to the API, so the
  model is never asked for two different lengths. A fractional total rounds
  up so the buffer never comes up short.

  Raises:
    ValueError: The total falls outside the 3-10 s the API can generate.
      Failing here surfaces as a per-item error instead of a silently
      shortened clip that leaves the transition without real surplus.
  """
  total = math.ceil(duration_seconds + transition_buffer_seconds)
  if not OMNI_MIN_DURATION_SECONDS <= total <= OMNI_MAX_DURATION_SECONDS:
    raise ValueError(
      f"Omni can only generate clips between {OMNI_MIN_DURATION_SECONDS} and "
      f"{OMNI_MAX_DURATION_SECONDS} seconds, but duration_seconds="
      f"{duration_seconds} plus transition_buffer_seconds="
      f"{transition_buffer_seconds:g} needs {total}. Shorten the scene so "
      f"that duration plus buffer is at most {OMNI_MAX_DURATION_SECONDS}."
    )
  return total


async def generate_video_omni_service(
  output_gcs_uri: str,
  prompt: str = "",
  image_gcs_uri: str = "",
  duration_seconds: int = 6,
  aspect_ratio: Literal["16:9", "9:16"] = "16:9",
  domain_constraints: str = "",
  transition_buffer_seconds: float = 0.0,
  output_dir: str = "tests",
) -> VideoMetadata:
  """Generate a video from text prompt and an optional first frame image using Omni model."""  # noqa: E501

  if not prompt and not image_gcs_uri:
    raise ValueError(
      "Either prompt or image_gcs_uri must be provided for video generation."
    )

  request_duration = _omni_request_duration(
    duration_seconds, transition_buffer_seconds
  )

  logger.info(
    f"Queueing video generation for: '{image_gcs_uri}', prompt: '{prompt}'"
  )

  # Step 1: Use Gemini to generate a prompt for video generation

  contents: types.ContentUnionDict = []

  if (
    image_gcs_uri
    and image_gcs_uri.strip()
    and image_gcs_uri.strip() not in ('""', "''")
  ):
    contents.append(
      convert_image_to_part(image=image_gcs_uri, mime_type="image/png")
    )
    contents.append(
      "Instruction: The provided image is the first frame. The generated video must start from this exact image. Refer to it as <FIRST_FRAME> in the video prompt."  # noqa: E501
    )

  if prompt:
    contents.append(f"Text prompt: {prompt}")

  # The transition buffer is added to the requested length so the concat step
  # has real surplus to spend on the transition. The duration is sent both as
  # the [0-Xs] timecode the prompt builder writes and as the API's duration
  # parameter; the model can still miss it slightly, which is why the concat
  # step measures each clip instead of trusting the request.
  contents.append(f"Expected video duration: {request_duration} seconds")

  if domain_constraints:
    contents.append(f"Constraints: {domain_constraints}")

  omni_prompt_builder_agent: GeminiAgent = AgentFactory.create_text_agent(
    agent_name="omni_video_prompt_builder"
  )
  resp: dict[
    str, str
  ] = await omni_prompt_builder_agent.generate_json_content_async(
    contents=contents
  )
  video_prompt: str = str(resp.get("video_prompt", "")).strip()

  logger.info(f"Generated video prompt: {video_prompt}")

  if domain_constraints:
    video_prompt = video_prompt + "\n\n" + domain_constraints

  # Step 2: Omni agent to generate a video from inputs
  omni_agent = AgentFactory.create_omni_agent()

  video_metadata: VideoMetadata = await omni_agent.generate_video(
    text=video_prompt,
    image_gcs_uris=[image_gcs_uri] if image_gcs_uri else [],
    aspect_ratio=aspect_ratio,
    output_dir=output_dir,
    output_gcs_uri=output_gcs_uri,
    duration_seconds=request_duration,
  )

  logger.info(
    f"Video generation completed. Output saved to {video_metadata.gcs_uri}"
  )

  return video_metadata


async def generate_video_with_references_omni_service(
  image_gcs_uris: list[str],
  output_gcs_uri: str,
  prompt: str = "",
  duration_seconds: int = 6,
  aspect_ratio: Literal["16:9", "9:16"] = "16:9",
  domain_constraints: str = "",
  transition_buffer_seconds: float = 0.0,
  output_dir: str = "",
) -> VideoMetadata:
  """Generate a video guided by reference images using the Omni model."""

  if not prompt and not image_gcs_uris:
    raise ValueError(
      "Either prompt or image_gcs_uris must be provided for reference video "
      "generation."
    )

  request_duration = _omni_request_duration(
    duration_seconds, transition_buffer_seconds
  )

  logger.info(
    "Queueing reference-guided video generation using Omni for: "
    f"{image_gcs_uris}, prompts: '{prompt}'"
  )

  # Step 1: Use Gemini to generate a prompt for video generation
  contents: types.ContentUnionDict = [
    "Reference images:",
    *[
      convert_image_to_part(image=gcs_uri, mime_type="image/png")
      for gcs_uri in image_gcs_uris
    ],
  ]

  if prompt:
    contents.append(f"Text prompt: {prompt}")

  # Net duration plus transition buffer, sent as the prompt timecode and as
  # the API duration, mirroring generate_video_omni_service.
  contents.append(f"Expected video duration: {request_duration} seconds")

  if domain_constraints:
    contents.append(f"Constraints: {domain_constraints}")

  omni_prompt_builder_agent: GeminiAgent = AgentFactory.create_text_agent(
    agent_name="omni_video_prompt_builder"
  )
  resp: dict[
    str, str
  ] = await omni_prompt_builder_agent.generate_json_content_async(
    contents=contents
  )
  video_prompt: str = str(resp.get("video_prompt", "")).strip()

  logger.info(f"Generated video prompt: {video_prompt}")

  if domain_constraints:
    video_prompt = video_prompt + "\n\n" + domain_constraints

  # Step 2: Omni agent to generate a video from inputs
  omni_agent = AgentFactory.create_omni_agent()

  video_metadata = await omni_agent.generate_video_from_references(
    text=video_prompt,
    image_gcs_uris=image_gcs_uris,
    aspect_ratio=aspect_ratio,
    output_dir=output_dir,
    output_gcs_uri=output_gcs_uri,
    duration_seconds=request_duration,
  )

  logger.info(
    f"Video generation completed. Output saved to {video_metadata.gcs_uri}"
  )

  return video_metadata
