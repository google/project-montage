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

"""generate storyboard tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from logging import Logger
from typing import Annotated, Literal

from google.genai import types
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from schemas import ImageMetadata, Storyboard
from schemas.duration import DurationPolicy
from schemas.storyboard import TRANSITION_BUFFER_SECONDS
from services.agents.factory import AgentFactory
from services.agents.text_agent import GeminiAgent


@dataclass
class StoryBoardGenerationRequest:
  """Request schema for the storyboard generation tools."""

  duration_seconds: Annotated[
    int,
    Field(
      description="The total desired time for the final video (seconds). Maximum is 60 seconds. If this value is not explicitly defined by the user, assume a default duration of 6 seconds for each source image or scene."  # noqa: E501
    ),  # noqa: E501
  ]
  user_context: Annotated[
    str,
    Field(
      description="User-provided information related to the video. This also includes previously generated storyboard for editing.",  # noqa: E501
    ),
  ] = "Generate a promotional video."
  source_images: Annotated[
    list[ImageMetadata],
    Field(
      description="List of user-provided images (scene backgrounds, etc.)."
    ),
  ] = field(default_factory=list)
  asset_images: Annotated[
    list[ImageMetadata],
    Field(
      description="List of character images from Asset Selection (with metadata and descriptions)."  # noqa: E501
    ),
  ] = field(default_factory=list)
  domain_constraints: Annotated[
    str,
    Field(
      description="Optional domain-specific constraints appended to the storyboard prompt. Leave empty for general-purpose use."  # noqa: E501
    ),
  ] = ""
  transition: Annotated[
    str,
    Field(
      description="Optional preferred transition between scenes (e.g. 'fade', 'none', 'dissolve'). Leave empty to let the storyboard writer choose."  # noqa: E501
    ),
  ] = ""
  video_model: Annotated[
    Literal["veo", "omni"] | None,
    Field(
      description="The video model that will render the scenes: 'veo' (generate_videos; scenes of 4, 6 or 8 seconds, only 'fade' or 'none' transitions) or 'omni' (generate_videos_omni / generate_videos_with_references_omni; scenes of 3 to 10 seconds). Pass the model of the tool you will call next. Leave unset for the legacy 4, 6 or 8 second scenes."  # noqa: E501
    ),
  ] = None

  def __post_init__(self):
    """Validate and enforce constraints after initialization."""
    if self.duration_seconds > 60:
      self.duration_seconds = 60

  def duration_policy(self) -> DurationPolicy:
    """The scene-length rule for this request's video model.

    Omni generates `transition_buffer_seconds` of extra footage for every
    scene but the last, which leaves less room under its 10 s cap, unless the
    user asked for hard cuts ("none"). The writer normally picks the
    transition itself, so a buffer is assumed unless "none" was requested.
    """
    buffer = 0.0
    if self.video_model == "omni" and self.transition.strip().lower() != "none":
      buffer = TRANSITION_BUFFER_SECONDS
    return DurationPolicy(self.video_model, buffer)

  def to_contents(self) -> types.ContentUnionDict:
    """Converts the request object into a formatted string for the LLM."""
    prompt_parts: types.ContentUnionDict = [
      f"**User Context:** {self.user_context}",
      f"**Target Duration:** {self.duration_seconds} seconds",
      f"**Allowed Scene Durations:** {self.duration_policy().describe()}",
    ]

    if self.transition:
      prompt_parts.append(f"**Preferred Transition:** {self.transition}")

    if self.source_images:
      prompt_parts.append("## **Source Images:**")
      for img in self.source_images:
        prompt_parts.extend(img.to_contents())

    if self.asset_images:
      prompt_parts.append("## **Assets Images:**")
      for img in self.asset_images:
        prompt_parts.extend(img.to_contents())

    if self.domain_constraints:
      prompt_parts.append(f"## **Constraints:** {self.domain_constraints}")

    return prompt_parts


def build_storyboard(
  storyboard_json: dict, request: StoryBoardGenerationRequest
) -> Storyboard:
  """Parses the writer's JSON and fits it to the request's video model."""
  return Storyboard.from_dict(
    storyboard_json,
    video_model=request.video_model,
    target_duration=request.duration_seconds,
  )


def register_generate_storyboard_tool(
  mcp: FastMCP, logger: Logger, bucket_name: str
) -> None:
  """Register the generate_storyboard_by_text tool on the provided MCP server."""  # noqa: E501

  @mcp.tool()
  async def generate_storyboard_by_text(
    request: StoryBoardGenerationRequest,
  ) -> Storyboard:
    """
    Generates a video storyboard consisting of multiple scenes based on user's context.

    Args:
      request: A StoryBoardGenerationByTextRequest object containing:
        - user_context: User-provided information related to the video. This also includes previously generated storyboard for editing.
        - duration_seconds: The total desired running time for the final video. Maximum is 60 seconds.
        - video_model: 'veo' or 'omni', the model of the video tool you will call next. It sets the scene lengths (veo: 4, 6 or 8 seconds; omni: 3 to 10). Leave unset for the legacy 4, 6 or 8 seconds.

    Returns:
      A Storyboard object with the global style and an ordered list of scenes. Scene durations are already fitted to `video_model` and to the requested total, `total_duration` is their sum, and `warnings` lists any adjustment made.
    """  # noqa: E501

    logger.info("Invoking generate_storyboard_by_text tool.")

    storyboard_writer_agent: GeminiAgent = AgentFactory.create_text_agent(
      agent_name="storyboard_writer"
    )
    storyboard_json = await storyboard_writer_agent.generate_json_content_async(
      contents=request.to_contents()
    )
    storyboard = build_storyboard(storyboard_json, request)

    logger.info(f"Done generating storyboard: {storyboard}")

    return storyboard

  @mcp.tool()
  async def generate_storyboard_by_image(
    request: StoryBoardGenerationRequest,
  ) -> Storyboard:
    """
    Generates a video storyboard consisting of multiple scenes based on user's requirements and images.

    Args:
      request: A StoryBoardGenerationRequest object containing:
        - user_context: User-provided information related to the video.
        - duration_seconds: The total desired running time for the final video. Maximum is 60 seconds.
        - source_images: List of user-provided images (scene backgrounds, locations, etc.).
        - asset_images: List of assets images.
        - video_model: 'veo' or 'omni', the model of the video tool you will call next. It sets the scene lengths (veo: 4, 6 or 8 seconds; omni: 3 to 10). Leave unset for the legacy 4, 6 or 8 seconds.

    Returns:
      A Storyboard object with the global style and an ordered list of scenes. Scene durations are already fitted to `video_model` and to the requested total, `total_duration` is their sum, and `warnings` lists any adjustment made.
    """  # noqa: E501

    logger.info("Invoking generate_storyboard_by_image tool.")

    storyboard_writer_agent: GeminiAgent = AgentFactory.create_text_agent(
      agent_name="image_to_storyboard_writer"
    )
    storyboard_json = await storyboard_writer_agent.generate_json_content_async(
      contents=request.to_contents()
    )
    storyboard = build_storyboard(storyboard_json, request)

    logger.info(f"Done generating storyboard: {storyboard}")

    return storyboard
