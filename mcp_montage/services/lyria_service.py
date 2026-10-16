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

"""Service for generating music using the Lyria API."""

import base64
import io
import tempfile

from google import genai
from pydub import AudioSegment, effects
from shared.config import config
from shared.constants import (
  GOOGLE_API_KEY,
  GOOGLE_CLOUD_PROJECT,
  GOOGLE_GENAI_USE_VERTEXAI,
)
from utils import log

logger = log.get_logger()

_DEFAULT_MUSIC_MODEL = "lyria-3-clip-preview"


def _get_genai_client() -> genai.Client:
  """Builds a genai client for Lyria requests.

  Lyria 3 models are only served from the Vertex AI "global" location,
  regardless of GOOGLE_CLOUD_LOCATION.
  """
  if GOOGLE_GENAI_USE_VERTEXAI:
    return genai.Client(
      vertexai=True,
      project=GOOGLE_CLOUD_PROJECT,
      location="global",
    )
  return genai.Client(api_key=GOOGLE_API_KEY)


async def generate_music(
  prompt: str,
  local_dir: str | None = None,
) -> str:
  """Generates music using the Lyria API via the Interactions API.

  Args:
      prompt: The prompt describing the music to generate.
      local_dir: (Optional) Local directory to save the generated music.

  Returns:
      Path to the generated music file.
  """
  music_model = config.get("music_model", _DEFAULT_MUSIC_MODEL)

  with tempfile.NamedTemporaryFile(
    suffix=".wav", dir=local_dir, delete=False
  ) as tmp_file:
    output_bgm_path = tmp_file.name

  logger.info(f"Input request to lyria ({music_model}): {prompt}")

  try:
    client = _get_genai_client()
    interaction = await client.aio.interactions.create(
      model=music_model,
      input=prompt,
    )
    logger.info("Lyria get Response")

    generated_audio = interaction.output_audio
    if generated_audio is None or generated_audio.data is None:
      raise ValueError("Lyria response did not contain audio output")

    decoded_audio_data = base64.b64decode(generated_audio.data)
    audio_format = (generated_audio.mime_type or "audio/mp3").split("/")[-1]
    if audio_format == "mpeg":
      audio_format = "mp3"

    audio_segment = AudioSegment.from_file(
      file=io.BytesIO(decoded_audio_data),
      format=audio_format,
    )
    audio_segment_norm = effects.normalize(audio_segment)
    audio_segment_norm.export(output_bgm_path, format="wav")
    logger.info(f"Save BGM Audio Successful: {output_bgm_path}")

    return output_bgm_path

  except Exception as e:
    raise ValueError(f"Generate Music Error: {e}") from e
