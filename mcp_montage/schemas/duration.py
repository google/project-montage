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

"""Scene duration rules for each video model.

The storyboard writer picks scene lengths, but what a clip can be depends on
the model that will render it. The rules live here, in code, so the prompt,
the request validation and the Omni service cannot drift apart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# The Omni API generates 3-10 s clips and takes the length as a whole number.
OMNI_MIN_DURATION_SECONDS: int = 3
OMNI_MAX_DURATION_SECONDS: int = 10

# Veo generates exactly 4, 6 or 8 s clips. This is also the legacy rule for a
# storyboard requested without a video model.
VEO_DURATIONS: tuple[int, ...] = (4, 6, 8)


@dataclass(frozen=True)
class DurationPolicy:
  """Which scene lengths a storyboard may use.

  `video_model` is "veo", "omni", or None for the legacy 4/6/8 rule.
  `transition_buffer_seconds` only matters for Omni: every scene but the last
  is generated `buffer` seconds longer, and the request is rounded up to a
  whole number of seconds and capped at 10, so a buffered scene has less room.
  """

  video_model: str | None = None
  transition_buffer_seconds: float = 0.0

  def _buffer_seconds(self, is_last: bool) -> int:
    if is_last:
      return 0
    return math.ceil(self.transition_buffer_seconds)

  def allowed(self, is_last: bool) -> tuple[int, ...]:
    """The net scene durations allowed at this position."""
    if self.video_model == "omni":
      cap = OMNI_MAX_DURATION_SECONDS - self._buffer_seconds(is_last)
      return tuple(range(OMNI_MIN_DURATION_SECONDS, cap + 1))
    return VEO_DURATIONS

  def describe(self) -> str:
    """The rule as a sentence for the storyboard writer's input."""
    if self.video_model == "omni":
      cap = OMNI_MAX_DURATION_SECONDS - self._buffer_seconds(False)
      low = OMNI_MIN_DURATION_SECONDS
      if cap == OMNI_MAX_DURATION_SECONDS:
        return (
          f"Each scene_duration is a whole number of seconds from {low} to "
          f"{cap}. Choose each scene's length by how much action it holds; "
          "scenes need not be equal."
        )
      return (
        f"Each scene_duration is a whole number of seconds from {low} to "
        f"{cap}, except the last scene, which may run from {low} to "
        f"{OMNI_MAX_DURATION_SECONDS}. Choose each scene's length by how "
        "much action it holds; scenes need not be equal."
      )
    values = VEO_DURATIONS
    return (
      "Each scene_duration must be exactly "
      f"{', '.join(str(v) for v in values[:-1])}, or {values[-1]} seconds."
    )

  def snap(self, value: int, is_last: bool) -> int:
    """The allowed duration nearest to `value`, preferring the shorter."""
    return min(self.allowed(is_last), key=lambda a: (abs(a - value), a))

  def fit(
    self, durations: list[int], target: int | None
  ) -> tuple[list[int], list[str]]:
    """Snaps each duration to an allowed value, then nudges toward `target`.

    Returns the fitted durations and a warning for every change. When the
    allowed values cannot sum to `target` exactly, the closest reachable
    total is kept and reported, never raised.
    """
    if not durations:
      return [], []

    warnings: list[str] = []
    fitted: list[int] = []
    last = len(durations) - 1
    for i, value in enumerate(durations):
      snapped = self.snap(value, is_last=i == last)
      if snapped != value:
        warnings.append(
          f"Scene {i + 1} duration {value}s is not allowed here; "
          f"changed to {snapped}s."
        )
      fitted.append(snapped)

    if target is not None and target > 0:
      before = sum(fitted)
      self._move_toward(fitted, target)
      after = sum(fitted)
      if after != before:
        warnings.append(
          f"Total duration adjusted from {before}s to {after}s "
          f"to match the {target}s target."
        )
      if after != target:
        warnings.append(
          f"The {target}s target cannot be met with the allowed scene "
          f"durations; {after}s is the closest."
        )

    return fitted, warnings

  def _move_toward(self, durations: list[int], target: int) -> None:
    """Steps scenes to the next allowed value until the total is closest."""
    last = len(durations) - 1
    while (gap := target - sum(durations)) != 0:
      grow = gap > 0
      # Even out the storyboard: lengthen the shortest scene first, or
      # shorten the longest.
      order = sorted(
        range(len(durations)),
        key=lambda i: durations[i] if grow else -durations[i],
      )
      for i in order:
        allowed = self.allowed(is_last=i == last)
        options = [
          a for a in allowed if (a > durations[i] if grow else a < durations[i])
        ]
        if not options:
          continue
        step = (min(options) if grow else max(options)) - durations[i]
        if abs(gap - step) < abs(gap):
          durations[i] += step
          break
      else:
        return
