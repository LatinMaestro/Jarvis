# Jarvis Clips

Someone in the Discord call says "Jarvis, clip that", and the last 30 seconds of the game are saved and posted in a Discord channel, with game and call sound. They can also ask for a length, up to 3 minutes, or for just the voices. At the end of the night, one double-click joins the night's clips into one unlisted YouTube video.

It runs on one Windows PC next to OBS. It is separate from the Jarvis bot and does not run on Railway.

Two small models do the listening, both on the PC. `jarvis_clip.onnx` spots "Jarvis, clip", and `jarvis_length.onnx` works out the length and whether someone asked for just the voices. They were trained for this by fine-tuning the encoder of OpenAI's [Whisper](https://github.com/openai/whisper) base.en (MIT) on requests mixed with other talkers, game noise and up to 20 people. No recordings of players were used. The training sound came from:

- computer voices: [Piper](https://github.com/rhasspy/piper) with the VCTK and LibriTTS-R voices
- real voices: Australian speakers in [Common Voice](https://commonvoice.mozilla.org) (CC0), "Jarvis" from [Picovoice's wake word benchmark](https://github.com/Picovoice/wake-word-benchmark) (Apache-2.0), and "clip" and "that" from [Multilingual Spoken Words](https://mlcommons.org/datasets/multilingual-spoken-words/) (CC BY 4.0)
- background noise: [ESC-50](https://github.com/karolpiczak/ESC-50) (CC BY-NC 3.0), so do not use the models commercially

- [Setup guide](SETUP.md)
- [What to say](COMMANDS.md)
- [Privacy](PRIVACY.md)

Run the tests with `python -m unittest discover -s tests -t .` from this folder.
