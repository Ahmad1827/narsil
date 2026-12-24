# Narsil

A video player that opens on a shelf of your movies and can subtitle any of them.

- **Library.** Reads uTorrent's list of downloads and shows each movie or series with its poster. Click to play.
  Titles are looked up on IMDb (and Apple's catalogue as a fallback) to find posters.
- **Subtitles.** Uses what is already there first: a file beside the video, a track inside it, or an earlier result.
  Otherwise it listens to the film with Whisper and translates the dialogue with TranslateGemma, starting from
  where you are watching. Both run on this computer: nothing you watch is sent anywhere. The first time, it
  downloads the two models (0.8 GB and 2.5 GB). Google Translate can be chosen instead in the subtitle menu.
- **Joining.** Drop in several videos, or Ctrl+click posters, and they play as one film without gaps. Cut each clip
  with `I` and `O`, drag to reorder, and save the result as one file.

- **Volume up to 300%.** Quiet films get louder without the loud scenes crackling.

## Install on Windows

    py -m pip install -r requirements.txt
    py tools\install_windows.py

## Keys

| Key | Does | Key | Does |
|---|---|---|---|
| Space | play / pause | F | full screen |
| ← → | 5 seconds (Ctrl: 1 minute) | ↑ ↓ | volume |
| N / P | next / previous | M | mute |
| V | show or hide subtitles | G / H | subtitles earlier / later |
| S | stop making subtitles | [ ] | slower / faster |
| I / O / R | cut in / cut out / remove cut | Ctrl+E | join into one file |
| Ctrl+L | playlist | L | repeat |
| A | picture fit | Backspace | back to the library |

## Tests

    python -m tests.run

## Models

Speech: [Whisper large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo) (MIT).
Translation: [TranslateGemma 4B](https://huggingface.co/google/translategemma-4b-it), used under the
[Gemma Terms of Use](https://ai.google.dev/gemma/terms). The models are downloaded by the app and are not part of this
repository.
