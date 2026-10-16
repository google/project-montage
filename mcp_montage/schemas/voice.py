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

"""Voice-casting schema shared between narrative and voiceover tools."""

from dataclasses import dataclass
from typing import Annotated

from pydantic import Field


@dataclass
class VoiceProfile:
  """Casting selection for a voiceover track.

  Produced by the `voice_profile_generator` -- ideally at narrative time,
  where the video and storyboard context is available -- and consumed by
  `generate_voiceover`. `audio_profile`, `voice_style`, `pace`, `accent` and
  `context` are free-text directions to the voice actor, written by the
  generator (the
  reference palette in the generator prompt only suggests wording; legacy
  palette keys are still expanded). `voice_name` is a prebuilt Gemini TTS
  voice from `voice_config.json`.
  """

  audio_profile: Annotated[
    str,
    Field(
      description="Free-text persona of the voice (e.g. 'A smooth, premium commercial voice -- polished and inviting.')."  # noqa: E501
    ),
  ]
  voice_style: Annotated[
    str,
    Field(
      description="Free-text delivery style (e.g. 'Empathetic -- warm, understanding, soft tone with gentle inflections.')."  # noqa: E501
    ),
  ]
  pace: Annotated[
    str,
    Field(description="Free-text pace (e.g. 'Natural conversational pace.')."),
  ]
  voice_name: Annotated[
    str,
    Field(
      description="Prebuilt Gemini TTS voice name (e.g. Kore, Sulafat, Charon)."  # noqa: E501
    ),
  ]
  accent: Annotated[
    str,
    Field(
      description="Free-text accent (e.g. 'a light Hindi-influenced English accent'). Empty means a natural native accent for the narration language."  # noqa: E501
    ),
  ] = ""
  context: Annotated[
    str,
    Field(
      description="Free-text performance brief written by the generator: it begins with 'Premium, production-grade voice-over.' and adds setting, audience, purpose and delivery arc beyond style, pace and accent. Empty means just the premium, production-grade cue."  # noqa: E501
    ),
  ] = ""
