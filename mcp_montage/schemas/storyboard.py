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

"""Storyboard output schemas returned by the storyboard generation tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import Field

from schemas.duration import DurationPolicy


def _coerce_duration(value: Any) -> int:
  """Coerces an LLM-provided scene duration into an int (defaults to 0)."""
  if isinstance(value, bool):
    return 0
  if isinstance(value, int):
    return value
  try:
    return int(str(value).strip())
  except (TypeError, ValueError):
    return 0


# What a storyboard says when narration is switched off.
NO_NARRATIVE_DIRECTION = "No narrative."

_FALSE_NARRATIVE_WORDS = frozenset({"false", "no", "0", "off", "none"})


def _coerce_has_narrative(value: Any) -> bool:
  """Coerces an LLM-provided `has_narrative` flag (defaults to True).

  Only an explicit "off" turns narration off: a missing, blank or unclear
  value keeps it on, so a storyboard that predates the field, or an answer
  the writer garbled, never silently drops the voice-over.
  """
  if isinstance(value, bool):
    return value
  if isinstance(value, int | float):
    return value != 0
  if isinstance(value, str):
    return value.strip().lower() not in _FALSE_NARRATIVE_WORDS
  return True


# The ffmpeg xfade filter names concatenate_videos accepts for a buffered
# transition, mirrored from ConcatenateVideosRequest.
KNOWN_XFADE_TRANSITIONS: frozenset[str] = frozenset(
  {
    "fade",
    "wipeleft",
    "wiperight",
    "wipeup",
    "wipedown",
    "slideleft",
    "slideright",
    "slideup",
    "slidedown",
    "circlecrop",
    "rectcrop",
    "distance",
    "fadeblack",
    "fadewhite",
    "radial",
    "smoothleft",
    "smoothright",
    "smoothup",
    "smoothdown",
    "circleopen",
    "circleclose",
    "vertopen",
    "vertclose",
    "horzopen",
    "horzclose",
    "dissolve",
    "pixelize",
    "diagtl",
    "diagtr",
    "diagbl",
    "diagbr",
    "hlslice",
    "hrslice",
    "vuslice",
    "vdslice",
    "hblur",
    "fadegrays",
    "wipetl",
    "wipetr",
    "wipebl",
    "wipebr",
    "squeezeh",
    "squeezev",
    "zoomin",
    "fadefast",
    "fadeslow",
    "hlwind",
    "hrwind",
    "vuwind",
    "vdwind",
    "coverleft",
    "coverright",
    "coverup",
    "coverdown",
    "revealleft",
    "revealright",
    "revealup",
    "revealdown",
  }
)

TRANSITION_BUFFER_SECONDS: float = 1.0


def _coerce_transition(value: Any) -> str:
  """Normalizes an LLM-provided transition name (defaults to 'fade').

  Falls back to 'fade' for any name that is not a known ffmpeg xfade
  filter, so an LLM-invented transition fails here instead of after N
  buffered Omni clips have already been generated for it.
  """
  name = str(value).strip().lower() if value is not None else ""
  if not name:
    return "fade"
  if name == "none" or name in KNOWN_XFADE_TRANSITIONS:
    return name
  return "fade"


def _buffer_for_transition(transition: str) -> float:
  """Seconds of extra footage each clip needs for this transition."""
  if transition == "none":
    return 0.0
  return TRANSITION_BUFFER_SECONDS


@dataclass
class SceneImage:
  """A reference image composited into a storyboard scene."""

  gcs_uri: Annotated[
    str, Field(description="GCS URI of the source or asset image.")
  ]
  image_description: Annotated[
    str,
    Field(description="Description of what the referenced image contains."),
  ] = ""


@dataclass
class StoryboardScene:
  """A single scene (short video clip) within a storyboard."""

  scene_id: Annotated[
    str, Field(description="A unique, creative name for the scene.")
  ]
  scene_duration: Annotated[
    int,
    Field(
      description="Duration of the scene in seconds. Veo scenes are 4, 6, or 8; Omni scenes are 3 to 10 (up to 9 when a transition buffer applies, except the last scene)."  # noqa: E501
    ),
  ]
  visual_description: Annotated[
    str,
    Field(description="Detailed description of the scene's visuals."),
  ]
  scene_number: Annotated[
    str,
    Field(description="Sequential scene number starting at 1."),
  ] = ""
  base_images: Annotated[
    list[SceneImage],
    Field(description="Reference images composited into the scene."),
  ] = field(default_factory=list)


@dataclass
class Storyboard:
  """A full storyboard: global style plus an ordered list of scenes."""

  story_mood_and_tone: Annotated[
    str,
    Field(description="The visual style, mood, and emotional quality."),
  ]
  every_scene_style: Annotated[
    str,
    Field(description="The artistic style applied to every generated image."),
  ]
  storyboard: Annotated[
    list[StoryboardScene],
    Field(description="The ordered list of scenes."),
  ] = field(default_factory=list)
  scene_number: Annotated[
    str,
    Field(description="Top-level scene number emitted by the text variant."),
  ] = ""
  transition: Annotated[
    str,
    Field(
      description="Transition applied at every scene boundary (e.g. 'fade', 'none', 'dissolve', 'wipeleft')."  # noqa: E501
    ),
  ] = "fade"
  transition_buffer_seconds: Annotated[
    float,
    Field(
      description="Extra seconds each non-final clip must be generated with so the transition consumes buffer instead of real footage. Derived from `transition`; 0.0 for 'none' and always for Veo, whose clips have no surplus. Pass to generate_videos_omni and concatenate_videos."  # noqa: E501
    ),
  ] = 0.0
  narrative_direction: Annotated[
    str,
    Field(
      description="How the finished video is narrated: language, voice and its character (including any accent the user asked for), tone and narrative approach, written by the storyboard writer from the user's request and the scenes (e.g. 'Educational voice-over in Thai, calm and clear'). 'No narrative.' when has_narrative is false. Empty on a storyboard that predates the field. Pass the whole storyboard JSON to `generate_narrative`, which follows it."  # noqa: E501
    ),
  ] = ""
  has_narrative: Annotated[
    bool,
    Field(
      description="False only when the user explicitly asked for no narration, no voice-over or a silent video. When false, skip generate_narrative, generate_voiceover and subtitle burn-in."  # noqa: E501
    ),
  ] = True
  video_model: Annotated[
    str | None,
    Field(
      description="The video model the scene durations were fitted to ('veo' or 'omni'). None means the legacy 4/6/8 rule with no fitting."  # noqa: E501
    ),
  ] = None
  total_duration: Annotated[
    int,
    Field(
      description="Sum of the scene durations in seconds, computed from the scenes."  # noqa: E501
    ),
  ] = 0
  warnings: Annotated[
    list[str],
    Field(
      description="Adjustments made after the writer answered, such as a scene duration snapped to an allowed value. Empty when nothing changed."  # noqa: E501
    ),
  ] = field(default_factory=list)

  @classmethod
  def from_dict(
    cls,
    data: dict[str, Any],
    video_model: str | None = None,
    target_duration: int | None = None,
  ) -> Storyboard:
    """Builds a Storyboard from the raw JSON dict produced by the LLM.

    Tolerates the two prompt shapes (text vs image variant) and coerces
    loosely-typed fields (e.g. string durations) into the schema types.

    Args:
      data: The parsed JSON object returned by the storyboard agent.
      video_model: "veo" or "omni" to fit scene durations, the transition
        and the buffer to that model, recording every change in `warnings`.
        None keeps the legacy behaviour: nothing is adjusted.
      target_duration: The total the user asked for. With a `video_model`,
        scene durations are nudged toward it.

    Returns:
      A populated Storyboard instance.

    Raises:
      ValueError: `video_model` is not "veo", "omni" or None.
    """
    if video_model not in (None, "veo", "omni"):
      raise ValueError(
        f"Unknown video_model {video_model!r}; expected 'veo' or 'omni'."
      )
    scenes: list[StoryboardScene] = []
    for raw in data.get("storyboard", []):
      if not isinstance(raw, dict):
        continue
      base_images = [
        SceneImage(
          gcs_uri=str(img.get("gcs_uri", "")),
          image_description=str(img.get("image_description", "")),
        )
        for img in raw.get("base_images", [])
        if isinstance(img, dict)
      ]
      scenes.append(
        StoryboardScene(
          scene_id=str(raw.get("scene_id", "")),
          scene_duration=_coerce_duration(raw.get("scene_duration", 0)),
          visual_description=str(raw.get("visual_description", "")),
          base_images=base_images,
        )
      )

    warnings: list[str] = []
    transition = _coerce_transition(data.get("transition"))
    if video_model == "veo":
      # Veo clips come out at exactly their length, so there is no surplus
      # for a transition to consume; concat only accepts fade/none then.
      buffer = 0.0
      if transition not in ("fade", "none"):
        warnings.append(
          f"Transition '{transition}' needs footage Veo clips do not have; "
          "changed to 'fade'."
        )
        transition = "fade"
    else:
      buffer = _buffer_for_transition(transition)

    if video_model is not None:
      policy = DurationPolicy(video_model, buffer)
      durations, fit_warnings = policy.fit(
        [scene.scene_duration for scene in scenes], target_duration
      )
      for scene, duration in zip(scenes, durations, strict=True):
        scene.scene_duration = duration
      warnings.extend(fit_warnings)

    # Numbered here, by position: the model's own numbering was unreliable.
    for number, scene in enumerate(scenes, start=1):
      scene.scene_number = str(number)

    has_narrative = _coerce_has_narrative(data.get("has_narrative"))
    narrative_direction = " ".join(
      str(data.get("narrative_direction") or "").split()
    )
    if not has_narrative and not narrative_direction:
      narrative_direction = NO_NARRATIVE_DIRECTION

    return cls(
      story_mood_and_tone=str(data.get("story_mood_and_tone", "")),
      every_scene_style=str(data.get("every_scene_style", "")),
      storyboard=scenes,
      scene_number=str(data.get("scene_number", "")),
      transition=transition,
      transition_buffer_seconds=buffer,
      narrative_direction=narrative_direction,
      has_narrative=has_narrative,
      video_model=video_model,
      total_duration=sum(scene.scene_duration for scene in scenes),
      warnings=warnings,
    )
